"""What the diagnostic commands are allowed to print.

``sutra status`` and ``sutra doctor`` describe a host installation, and that
description is what a user pastes into a bug report. A credential that reaches a
diagnostic field — a provider config value, a probe error, an MCP entry, a URL
with a token in its query — must not be reproduced, while ordinary text must
survive untouched: a report whose paths, versions and English have been mangled
is not worth reading.
"""

from __future__ import annotations

import base64
import io
import json
import sys
import types
from pathlib import Path

import pytest

from conftest import plugin_module

PACKAGE = "sutra_plugin"

redact = plugin_module("redact")
cli = plugin_module("cli")
ui = plugin_module("ui")

#: The body of every synthetic credential below. It is concatenated at import
#: time so no line of this file spells a value in a provider's token format: a
#: test needs the shape a rule keys on, never a copy of a live key.
BODY = "fixturevalue"

#: A value long enough to be a secret and recognisable enough to grep for.
TOKEN = BODY
URL = f"https://api.example.invalid/v1/models?token={TOKEN}"


def keyed(prefix: str, body: str = BODY) -> str:
    """A synthetic credential: the prefix a rule keys on, then a word body."""
    return prefix + body


# --- the shapes a credential is written in -------------------------------

@pytest.mark.parametrize("prefix, body", [
    ("sk-", BODY),
    ("ghp_", BODY),
    ("gho_", BODY),
    ("github_pat_", BODY),
    ("xoxb-", BODY),
    ("xoxp-", BODY),
    ("AKIA", "FIXTUREVALUE"),
    ("ASIA", "FIXTUREVALUE"),
], ids=["anthropic", "github-pat", "github-oauth", "github-fine-grained",
        "slack-bot", "slack-user", "aws-key", "aws-temporary"])
def test_a_prefixed_key_is_replaced(prefix, body):
    secret = keyed(prefix, body)
    masked = redact.redact_secrets(f"value={secret} end")
    assert masked == f"value={prefix}{redact.MARKER} end"
    assert secret not in masked


@pytest.mark.parametrize("field", [
    "key", "token", "secret", "password", "api_key", "api-key", "authorization",
    "KEY", "TOKEN", "Secret", "API_KEY", "Authorization",
], ids=["key", "token", "secret", "password", "api-key-underscore",
        "api-key-dash", "authorization", "key-upper", "token-upper",
        "secret-title", "api-key-upper", "authorization-title"])
def test_an_assignment_to_a_credential_field_is_replaced(field):
    masked = redact.redact_secrets(f"{field}={TOKEN}")
    assert masked == f"{field}={redact.MARKER}"


def test_an_assignment_survives_spaces_around_the_equals_sign():
    assert redact.redact_secrets(f"  token = {TOKEN}  ") == \
        f"  token = {redact.MARKER}  "


def test_a_bearer_token_is_replaced_and_the_scheme_kept():
    masked = redact.redact_secrets(f"Authorization: Bearer {BODY}")
    assert masked == f"Authorization: Bearer {redact.MARKER}"


@pytest.mark.parametrize("header", ["Bearer", "bearer", "BEARER"])
def test_the_bearer_scheme_is_matched_in_any_case(header):
    assert redact.redact_secrets(f"authorization: {header} {TOKEN}") == \
        f"authorization: {header} {redact.MARKER}"


def test_a_url_is_redacted_in_its_userinfo_and_in_its_query():
    masked = redact.redact_secrets(f"https://user:{TOKEN}@host.invalid/?token={TOKEN}")
    assert masked == "https://user:[redacted]@host.invalid/?token=[redacted]"


def test_a_url_whose_whole_userinfo_is_a_key_is_redacted():
    masked = redact.redact_secrets(f"https://{keyed('ghp_')}@github.invalid/x")
    assert masked == "https://[redacted]@github.invalid/x"


def test_redaction_is_idempotent():
    once = redact.redact_secrets(f"token={TOKEN} https://u:{TOKEN}@h.invalid/?key={TOKEN}")
    assert redact.redact_secrets(once) == once


def test_a_redacted_value_keeps_no_tail():
    body = TOKEN[-6:]
    masked = redact.redact_secrets(f"token={TOKEN}")
    assert body not in masked


# --- ordinary text must come through unchanged ---------------------------

@pytest.mark.parametrize("text", [
    "/home/someone/.config/sutra/settings.json",
    "C:\\Users\\someone\\AppData\\Roaming\\sutra\\settings.json",
    "sutra 1.2.3 on python 3.13.5",
    "host=127.0.0.1 port=8787",
    "tier=strict",
    "commit deadbeef",
    "reason=client is not installed",
    "reason=no SUTRA adapter; add the sutra MCP server by hand",
    "automatic=True trusted=yes enabled=false",
    "mode=balanced policy=off reuse=on recovery=on max_bytes=24576",
    "mcp=configured plugin=installed hook=not installed",
    "key=short token=1234567",
    "Bearer tokens are long lived",
], ids=["posix-path", "windows-path", "versions", "loopback-host", "short-hex",
        "english-reason", "english-sentence", "booleans", "optimization-line",
        "status-fields", "short-values", "prose", "tier"])
def test_ordinary_text_is_left_alone(text):
    assert redact.redact_secrets(text) == text


def test_an_empty_report_is_unchanged():
    assert redact.redact_secrets("") == ""


# --- the verbatim shapes a diagnostic row can carry ----------------------

@pytest.mark.parametrize("secret", [
    keyed("ghp_"),
    keyed("sk-"),
    keyed("AKIA", "FIXTUREVALUE"),
])
def test_every_shape_is_gone_from_a_report(secret):
    text = f"claude: error: probe failed for https://h.invalid/?token={secret}"
    assert secret not in redact.redact_secrets(text)


# --- the printing boundary ----------------------------------------------

def test_output_that_raises_still_reaches_the_terminal(capsys):
    with pytest.raises(RuntimeError):
        with redact.redacted_stdout():
            print(f"token={TOKEN}")
            raise RuntimeError("boom")
    out = capsys.readouterr().out
    assert "token=[redacted]" in out
    assert TOKEN not in out


def test_capture_without_encoding_keeps_utf8_box_drawing(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("SUTRA_JSON", raising=False)

    class EncodinglessTty(io.StringIO):
        encoding = None

        def isatty(self):
            return True

    outer = EncodinglessTty()
    monkeypatch.setattr(sys, "stdout", outer)
    assert redact._Capture(outer).encoding == "utf-8"
    with ui.theme_session(outer):
        with redact.redacted_stdout():
            ui.print_panel("Title", ["box body"])

    rendered = outer.getvalue()
    assert "┌" in rendered and "─" in rendered and "│" in rendered
    assert "box body" in rendered


def _rows_with_error(message):
    return [{"client": "claude", "error": message},
            {"client": "opencode", "plugin": "installed", "mcp": "configured"}]


def test_status_redacts_a_token_in_a_probe_error(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: _rows_with_error(URL))
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert f"token={TOKEN}" not in out
    assert "token=[redacted]" in out


def test_status_returns_one_when_nothing_is_configured(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: [{
        "client": "claude", "hook": False, "mcp": "not configured",
        "automatic": False,
    }])
    assert cli.main(["status"]) == 1
    assert "claude:" in capsys.readouterr().out


def test_status_json_is_redacted_too(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: _rows_with_error(URL))
    assert cli.main(["status", "--json"]) == 0
    out = capsys.readouterr().out
    assert TOKEN not in out
    assert json.loads(out)[0]["error"] == "https://api.example.invalid/v1/models?token=[redacted]"


def _doctor_that_fails(message):
    def doctor(**_kwargs):
        raise RuntimeError(message)
    return doctor


def test_doctor_redacts_a_token_in_an_adapter_error(monkeypatch, capsys):
    fake = types.SimpleNamespace(
        binary=lambda: True,
        settings_path=lambda: Path("/nonexistent/claude-settings.json"),
        doctor=_doctor_that_fails(f"probe failed for {URL}"),
    )
    monkeypatch.setattr(sys.modules[PACKAGE], "claude_code", fake, raising=False)
    monkeypatch.setitem(sys.modules, f"{PACKAGE}.claude_code", fake)
    assert cli.main(["doctor", "--client", "claude"]) == 1
    out = capsys.readouterr().out
    assert f"token={TOKEN}" not in out
    assert "token=[redacted]" in out


# --- credential fields in the forms configuration and JSON use -----------

#: Synthetic values built by concatenation, never spelled as a credential.
VALUE = "abcdef" + "123456"
LONG_VALUE = "abcdef" + "1234567890"
PASSWORD = "hunter2" + "hunter2"
AWS_VALUE = "wJalr" + "XXXXXXXXXXXX" + "EXAMPLEKEY"


@pytest.mark.parametrize("text, expected", [
    (f'{{"password": "{PASSWORD}", "api_key": "{VALUE}"}}',
     f'{{"password": "{redact.MARKER}", "api_key": "{redact.MARKER}"}}'),
    (f'{{"token": "{VALUE}"}}', f'{{"token": "{redact.MARKER}"}}'),
    (f"{{'secret': '{VALUE}'}}", f"{{'secret': '{redact.MARKER}'}}"),
    (f"OPENAI_API_KEY={LONG_VALUE}", f"OPENAI_API_KEY={redact.MARKER}"),
    (f"AWS_SECRET_ACCESS_KEY={AWS_VALUE}", f"AWS_SECRET_ACCESS_KEY={redact.MARKER}"),
    (f"aws_secret_access_key={AWS_VALUE}", f"aws_secret_access_key={redact.MARKER}"),
    (f"api_key: {LONG_VALUE}", f"api_key: {redact.MARKER}"),
    (f"secret: {LONG_VALUE}", f"secret: {redact.MARKER}"),
    (f"https://host/path?access_token={VALUE}",
     f"https://host/path?access_token={redact.MARKER}"),
    (f"password {PASSWORD}", f"password {redact.MARKER}"),
], ids=["json-password-api-key", "json-token", "single-quoted-json",
        "prefixed-env-api-key", "prefixed-env-aws-secret", "lowercase-prefixed",
        "colon-api-key", "colon-secret", "query-access-token", "space-password"])
def test_credential_fields_in_json_colon_and_prefixed_forms_are_redacted(text, expected):
    assert redact.redact_secrets(text) == expected


@pytest.mark.parametrize("text, expected", [
    (f'{{"password": "{PASSWORD} with spaces"}}',
     f'{{"password": "{redact.MARKER}"}}'),
    (f"{{'secret': '{VALUE}, comma'}}",
     f"{{'secret': '{redact.MARKER}'}}"),
    (f'{{"token": "{VALUE}\\"quoted\\""}}',
     f'{{"token": "{redact.MARKER}"}}'),
], ids=["space", "comma", "escaped-quote"])
def test_a_quoted_credential_may_hold_spaces_commas_or_quotes(text, expected):
    assert redact.redact_secrets(text) == expected


@pytest.mark.parametrize("field", [
    "access_token", "access-token", "refresh_token", "id_token",
    "client_secret", "client-secret",
])
def test_the_extra_credential_field_names_are_redacted(field):
    assert redact.redact_secrets(f"{field}={VALUE}") == f"{field}={redact.MARKER}"


# --- Basic credentials, PEM private keys and bare JWTs --------------------

BASIC = base64.b64encode(b"user:" + BODY.encode()).decode()
JWT = ".".join(["eyJ" + "headerfixture", "eyJ" + "payloadfixture",
                "signaturefixture"])
PEM_BODY = base64.b64encode(b"SUTRA PRIVATE KEY FIXTURE").decode()
PEM_BEGIN = "-----BEGIN " + "RSA " + "PRIVATE KEY-----"
PEM = (PEM_BEGIN + "\n"
       + PEM_BODY + "\n"
       "-----END " + "RSA " + "PRIVATE KEY-----")


@pytest.mark.parametrize("text, expected", [
    (f"Authorization: Basic {BASIC}", "Authorization: Basic [redacted]"),
    (f"authorization=Basic {BASIC}", "authorization=Basic [redacted]"),
    (f"authorization: basic {BASIC}", "authorization: basic [redacted]"),
], ids=["header-colon", "assignment-equals", "lowercase-scheme"])
def test_basic_authorization_keeps_the_scheme_and_drops_the_body(text, expected):
    assert redact.redact_secrets(text) == expected


def test_a_pem_private_key_block_collapses_to_the_marker():
    text = f"before\n{PEM}\nafter"
    masked = redact.redact_secrets(text)
    assert masked == f"before\n{redact.MARKER}\nafter"
    assert "PRIVATE KEY" not in masked


def test_a_truncated_pem_private_key_block_is_still_redacted():
    text = f"before\n{PEM_BEGIN}\n{PEM_BODY}\ncut off"
    masked = redact.redact_secrets(text)
    assert masked == f"before\n{redact.MARKER}"
    assert PEM_BODY not in masked
    assert "PRIVATE KEY" not in masked


def test_a_bare_jwt_is_redacted_without_a_prefix():
    masked = redact.redact_secrets(f"cookie {JWT} end")
    assert masked == f"cookie {redact.MARKER} end"
    assert JWT not in masked


# --- URL userinfo credentials ---------------------------------------------

@pytest.mark.parametrize("credential", [VALUE, keyed("ghp_"), JWT],
                         ids=["body-with-digit", "prefixed-key", "jwt"])
def test_a_credential_used_as_the_url_username_is_redacted(credential):
    masked = redact.redact_secrets(f"https://{credential}:x@host.invalid/")
    assert masked == "https://[redacted]:[redacted]@host.invalid/"


def test_an_ordinary_username_in_a_url_survives():
    masked = redact.redact_secrets(f"https://user_name_here:{TOKEN}@host.invalid/")
    assert masked == f"https://user_name_here:{redact.MARKER}@host.invalid/"
    assert redact.redact_secrets("https://user_name_here@host.invalid/") == \
        "https://user_name_here@host.invalid/"


# --- both streams and exceptions at the boundary --------------------------

def test_stderr_printed_inside_the_block_is_redacted(capsys):
    with redact.redacted_stdout():
        cli.print_error(f"probe failed for token={TOKEN}")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert TOKEN not in captured.err
    assert "token=[redacted]" in captured.err


def test_an_unhandled_exception_is_reported_redacted_and_still_raised(capsys):
    with pytest.raises(RuntimeError) as excinfo:
        with redact.redacted_stdout():
            print(f"started token={TOKEN}")
            raise RuntimeError(f"probe failed for token={TOKEN}")
    captured = capsys.readouterr()
    assert "started token=[redacted]" in captured.out
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err
    assert "[redacted]" in captured.err
    assert TOKEN not in str(excinfo.value)


def test_status_redacts_an_unexpected_exception(monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise RuntimeError(f"probe failed for token={TOKEN}")

    monkeypatch.setattr(cli, "_rows", boom)
    with pytest.raises(RuntimeError):
        cli.main(["status"])
    captured = capsys.readouterr()
    assert TOKEN not in captured.err
    assert "token=[redacted]" in captured.err


def test_redacts_output_preserves_the_return_value_and_exception_type(capsys):
    @redact.redacts_output
    def report():
        print(f"token={TOKEN}")
        return 42

    assert report() == 42
    assert "token=[redacted]" in capsys.readouterr().out

    class ProbeFailure(Exception):
        pass

    @redact.redacts_output
    def failing():
        raise ProbeFailure(f"token={TOKEN}")

    with pytest.raises(ProbeFailure) as excinfo:
        failing()
    assert type(excinfo.value) is ProbeFailure
    assert TOKEN not in capsys.readouterr().err
