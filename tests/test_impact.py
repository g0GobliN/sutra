import json
from datetime import timedelta
from queue import Queue

from sutra import impact, metrics


def test_impact_records_only_allowlisted_measurements(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    monkeypatch.setattr(impact, "_pending", Queue())
    metrics.record_provider_usage({"input_tokens": 42, "session_id": "private-session"})
    metrics.record_restore({"status": "ok", "data": "private-content"})
    samples = [impact._pending.get_nowait(), impact._pending.get_nowait()]
    impact._write(samples)
    assert impact.cli(["report", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["hours_with_data"] == 1
    assert report["counters"] == {
        "provider_samples": 1, "provider_reported": 1, "provider_input_tokens": 42,
        "restore_samples": 1, "restore_ok": 1,
    }


def test_impact_upload_is_opt_in_and_retries_immutable_batch(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    now = impact._now()
    with impact._database() as db:
        db.execute("INSERT INTO enrollment VALUES (1,?,?,?,?)",
                   ("http://127.0.0.1:8000", "deployment", "credential", now.isoformat()))
    impact._write([
        (now - timedelta(seconds=1), {"tool_samples": 40}),
        (now + timedelta(seconds=1), {"tool_samples": 2}),
    ])
    assert impact.report(7)["counters"] == {"tool_samples": 42}
    attempts = []

    def post(_origin, path, payload, _token):
        assert path == "/v1/metrics"
        attempts.append(payload)
        assert payload["counters"] == {"tool_samples": 2}
        return {} if len(attempts) == 1 else {"batch_id": payload["batch_id"]}

    monkeypatch.setattr(impact, "_post", post)
    for _ in range(3):
        impact._forward(False)
    assert len(attempts) == 2
    assert attempts[0] == attempts[1]


def test_impact_defaults_to_off_and_report_does_not_create_store(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    monkeypatch.delenv("SUTRA_IMPACT", raising=False)
    impact.start()
    assert not impact.is_active()
    assert impact.report(7)["counters"] == {}
    assert not impact._path().exists()
