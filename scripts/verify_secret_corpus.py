"""Vérifie le corpus 03 après redéploiement du marqueur REDACTED.

Exécuter dans l'environnement de l'API. Le corpus est transmis en Base64 en argument
ou lu depuis --fixture. Son tableau logs reste intact : seule l'enveloppe est fraîche.
La signature existante est vérifiée ; aucune clé privée ni configuration n'est changée.
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg

sys.path.insert(0, "/srv")
from app import hklib, storage


def run(args, report):
    raw = base64.b64decode(args.fixture_b64, validate=True) if args.fixture_b64 else Path(args.fixture).read_bytes()
    batch = json.loads(raw)
    pattern = base64.b64decode(args.detector_pattern_b64, validate=True).decode()
    checks = report["checks"]

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}", flush=True)
        if not ok:
            raise RuntimeError("check_failed")

    report.update(fixture="KIT/sample-corpus/03-secret-leak-batch.json", fixture_sha256=hashlib.sha256(raw).hexdigest(),
                  deployment=args.deployment, logs_preserved=True, official_detector_changed=False)
    with urlopen('http://127.0.0.1:8080/health', timeout=3) as response:
        health = json.loads(response.read())
    report['health_before'] = health['status']
    if health['status'] != 'healthy':
        report['state'] = 'WAIT_FOR_FULL_HEALTH'
        return
    marker, _ = storage.redact_secrets('Bearer HKDEV-postfix-check')
    check('deployed_redacted_marker', marker == '[REDACTED:token]')
    check('fixture_payload_intact', hklib.payload_hash(batch['logs']) == batch['payload_hash'])
    check('fixture_key_authorized', hklib.key_fingerprint(batch['public_key']) == os.environ['HK_GENERATOR_KEY_FINGERPRINT'].lower())
    check('original_signature_valid', hklib.verify_signature(hklib.load_public_key(batch['public_key']), batch['logs'], batch['signature']))
    expected_rows = sum(bool(storage.redact_secrets(log['free_text'])[1]) for log in batch['logs'])
    kinds = set()
    for log in batch['logs']:
        kinds.update(storage.redact_secrets(log['free_text'])[1])
    check('all_four_secret_families_in_fixture', kinds == {'token', 'password', 'cookie', 'key'})
    batch.update(batch_id=str(uuid4()), created_at=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
                 pow_challenge='postfix-' + str(uuid4()), pow_difficulty=8)
    nonce = 0
    while not hklib.pow_ok(batch['pow_challenge'], batch['payload_hash'], nonce, 8):
        nonce += 1
    batch['pow_nonce'] = nonce
    report.update(batch_id=batch['batch_id'], event_count=len(batch['logs']))
    request = Request('http://127.0.0.1:8080/ingest/batch', data=json.dumps(batch).encode(),
                      headers={'Content-Type':'application/json'}, method='POST')
    with urlopen(request, timeout=10) as response:
        check('fresh_envelope_accepted', response.status in (200, 202), f'HTTP {response.status}')
    with psycopg.connect(host='hot', dbname=os.environ['HK_DB_NAME'], user=os.environ['HK_DB_USER'], password=os.environ['HK_DB_PASSWORD']) as db:
        counts = db.execute(
            "SELECT count(*), count(*) FILTER (WHERE strpos(content_masked,'HKDEV')>0),"
            " count(*) FILTER (WHERE strpos(content_masked,'[SECRET:')>0),"
            " count(*) FILTER (WHERE strpos(content_masked,'[REDACTED:')>0),"
            " count(*) FILTER (WHERE content_masked ~* %s) FROM events WHERE batch_id=%s",
            (pattern, batch['batch_id']),
        ).fetchone()
    report['database'] = dict(zip(('rows','raw_secret_markers','old_placeholders','redacted_rows','official_regex_matches'), counts))
    check('all_fixture_events_stored', counts[0] == len(batch['logs']))
    check('no_raw_secret_marker', counts[1] == 0)
    check('no_old_secret_placeholder', counts[2] == 0)
    check('new_redacted_placeholders', counts[3] == expected_rows)
    check('official_detector_regex_zero_on_new_batch', counts[4] == 0)

    from urllib.parse import urlencode
    samples = []
    for index in range(6):
        row = {'at':datetime.now(timezone.utc).isoformat()}
        for name, expression in [('instant','hk_db_secret_scan_suspects'), ('panel_15m','max_over_time(hk_db_secret_scan_suspects[15m])')]:
            with urlopen('http://prometheus:9090/api/v1/query?' + urlencode({'query':expression}), timeout=5) as response:
                result = json.loads(response.read())
            values = [float(item['value'][1]) for item in result['data']['result']]
            row[name] = values
            if name == 'instant':
                check('official_instant_zero_sample_' + str(index + 1), bool(values) and all(value == 0 for value in values))
        samples.append(row)
        if index < 5:
            time.sleep(5)
    report['monitoring_samples'] = samples
    report['panel_historical_only'] = any(value > 0 for sample in samples for value in sample['panel_15m'])
    report['state'] = 'VERIFIED'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', default='KIT/sample-corpus/03-secret-leak-batch.json')
    parser.add_argument('--fixture-b64')
    parser.add_argument('--detector-pattern-b64', required=True)
    parser.add_argument('--deployment', required=True)
    args = parser.parse_args()
    started = time.monotonic()
    report = {'stage':'postfix-secret-corpus', 'started_at':datetime.now(timezone.utc).isoformat(), 'checks':[]}
    try:
        run(args, report)
    except Exception as exc:
        report['error'] = type(exc).__name__
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    report['duration_seconds'] = round(time.monotonic() - started, 3)
    report['passed'] = sum(item['ok'] for item in report['checks'])
    report['failed'] = len(report['checks']) - report['passed']
    report['result'] = 'PASS' if report.get('state') == 'VERIFIED' and not report.get('error') else ('WAIT' if report.get('state') == 'WAIT_FOR_FULL_HEALTH' else 'FAIL')
    print('REDACTION_REPORT=' + json.dumps(report, ensure_ascii=False), flush=True)
    sys.exit(0 if report['result'] == 'PASS' else (3 if report['result'] == 'WAIT' else 1))
