"""Collecte passive C4 : métriques du gateway, sans lancer de charge ni redéployer.

Le client SSH et la date de début sont passés en arguments locaux. Les coordonnées
de connexion ne sont jamais inscrites dans les preuves. Le rapport distingue les
observations serveur d'une validation de charge et ne prétend pas mesurer le p99 client.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import time


REMOTE = r'''
import json, subprocess, time
from datetime import datetime, timezone
try:
    ids = subprocess.check_output(['docker','ps','--filter','label=hk2026.role=gateway','--format','{{.ID}}'], text=True).split()
    if len(ids) != 1:
        raise RuntimeError('gateway_count')
    code = "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8080/metrics', timeout=3).read().decode())"
    for index in range(SAMPLE_COUNT):
        started = time.monotonic()
        try:
            raw = subprocess.check_output(['docker','exec',ids[0],'python','-c',code], text=True, timeout=8)
            metrics = {}
            for line in raw.splitlines():
                if line.startswith(('hk_', 'process_cpu_seconds_total ', 'process_resident_memory_bytes ', 'process_start_time_seconds ')):
                    key, value = line.rsplit(' ', 1)
                    number = float(value)
                    if number == number and abs(number) != float('inf'):
                        metrics[key] = number
            print(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'metrics': metrics}), flush=True)
        except Exception as exc:
            print(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'error': type(exc).__name__}), flush=True)
        if index + 1 < SAMPLE_COUNT:
            time.sleep(max(0, SAMPLE_INTERVAL - (time.monotonic() - started)))
except Exception as exc:
    print(json.dumps({'error': type(exc).__name__}), flush=True)
'''


def summary(samples):
    good = [sample for sample in samples if 'metrics' in sample]
    result = {'samples': len(samples), 'usable_samples': len(good), 'errors': len(samples) - len(good),
              'client_p99_seconds': None, 'generator_command': None, 'claim': 'passive_server_observation_only'}
    if len(good) < 2:
        result['state'] = 'insufficient_observations'
        return result
    first, last = good[0], good[-1]
    duration = (datetime.fromisoformat(last['at']) - datetime.fromisoformat(first['at'])).total_seconds()
    before, after = first['metrics'], last['metrics']
    changed = before.get('process_start_time_seconds') != after.get('process_start_time_seconds')
    accepted = after.get('hk_logs_accepted_total', 0) - before.get('hk_logs_accepted_total', 0)
    result.update(observed_seconds=round(duration, 3), accepted_events=accepted,
                  accepted_events_per_second=round(accepted / duration, 3) if duration > 0 else None,
                  api_restarted=changed)
    buckets = []
    for key, value in after.items():
        if key.startswith('hk_ingestion_seconds_bucket{'):
            match = re.search(r'le="([^"]+)"', key)
            if match and key in before:
                buckets.append((float(match[1]), value - before[key]))
    count = after.get('hk_ingestion_seconds_count', 0) - before.get('hk_ingestion_seconds_count', 0)
    result['ingested_batches'] = count
    result['server_p99_seconds_estimate'] = None
    if not changed and accepted >= 0 and count > 0 and buckets:
        rank, previous_bound, previous_count = .99 * count, 0.0, 0.0
        for bound, cumulative in sorted(buckets):
            if cumulative >= rank:
                estimate = previous_bound if bound == float('inf') else previous_bound + (
                    (rank - previous_count) / (cumulative - previous_count) * (bound - previous_bound)
                    if cumulative > previous_count else 0)
                result['server_p99_seconds_estimate'] = estimate
                break
            previous_bound, previous_count = bound, cumulative
    result['http_5xx'] = sum(value - before.get(key, 0) for key, value in after.items()
                            if key.startswith('hk_http_requests_total{') and re.search(r'code="5[0-9][0-9]"', key))
    result['audit_chain_values'] = sorted({sample['metrics'].get('hk_chain_valid{chain="audit"}') for sample in good
                                         if 'hk_chain_valid{chain="audit"}' in sample['metrics']})
    result['state'] = 'api_restarted_or_counter_reset' if changed or accepted < 0 else (
        'load_observed' if accepted > 0 else 'no_ingestion_observed')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ssh-target', required=True)
    parser.add_argument('--start', required=True, help='date ISO-8601 avec fuseau explicite')
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--duration', type=int, default=120)
    parser.add_argument('--interval', type=int, default=5)
    args = parser.parse_args()
    planned = datetime.fromisoformat(args.start)
    if planned.tzinfo is None or args.interval < 1 or args.duration < args.interval:
        parser.error('timezone and positive sampling window required')
    while True:
        remaining = planned.timestamp() - time.time()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 10))
    started = datetime.now(timezone.utc).isoformat()
    count = args.duration // args.interval + 1
    source = REMOTE.replace('SAMPLE_COUNT', str(count)).replace('SAMPLE_INTERVAL', str(args.interval))
    samples = []
    try:
        run = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', args.ssh_target, 'python3', '-'],
                             input=source, capture_output=True, text=True, timeout=args.duration + 90)
        for line in run.stdout.splitlines():
            try:
                sample = json.loads(line)
                if isinstance(sample, dict):
                    samples.append(sample)
            except ValueError:
                pass
        if run.returncode:
            samples.append({'error': 'SSH_nonzero_exit', 'returncode': run.returncode})
    except Exception as exc:
        samples.append({'error': type(exc).__name__})
    report = {'stage': 'C4-passive-observation', 'planned_start': args.start, 'started_at': started,
              'finished_at': datetime.now(timezone.utc).isoformat(), 'sample_interval_seconds': args.interval,
              'remote_command': "docker exec <gateway> python -c <GET localhost:8080/metrics>",
              'summary': summary(samples), 'samples': samples}
    proofs = args.workspace.resolve() / 'preuves'
    proofs.mkdir(exist_ok=True)
    name = 'C4-' + planned.strftime('%Y%m%d-%H%M') + '.json'
    (proofs / name).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    result = report['summary']
    note = (f"\n### Observation passive C4 — {planned.strftime('%Y-%m-%d %H:%M %z')}\n\n"
            f"Rapport : `preuves/{name}`. État : `{result['state']}` ; "
            f"{result['usable_samples']}/{result['samples']} échantillons exploitables. "
            f"Débit serveur moyen : {result.get('accepted_events_per_second')} événements/s ; "
            f"p99 serveur estimé : {result.get('server_p99_seconds_estimate')} s.\n\n"
            "Collecte en lecture seule des métriques, sans lancement de charge ni redéploiement. "
            "La commande et le p99 du générateur client doivent être fournis par airkha. "
            "Ces observations ne suffisent pas à cocher la validation de charge finale.\n")
    with (args.workspace / 'PREUVES.md').open('a', encoding='utf-8') as stream:
        stream.write(note)


if __name__ == '__main__':
    main()
