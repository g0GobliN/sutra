"""Redaction of credential-shaped values in what the diagnostic commands print.

``sutra status`` and ``sutra doctor`` describe a host installation, and that
description is what a user pastes into a bug report. A credential can reach a
diagnostic field on the way: a provider config value, a probe error string, an
MCP entry, a URL with a token in its query. Printing it verbatim publishes the
credential, so the printing path runs what it prints through
:func:`redact_secrets` first.

The helper is deliberately narrow. It replaces the secret part of a value that
matches a known credential shape and leaves everything else alone, because a
report whose paths, versions and plain English have been mangled is not worth
reading. Standard library only: this runs on the diagnostic path of an install
and must not add a dependency.
"""

from __future__ import annotations

import contextlib
import functools
import io
import re
import sys
from collections.abc import Callable, Iterator
from typing import TypeVar

#: What replaces a secret. Fixed text, so a redacted report stays greppable and
#: a reader can see that a value was withheld rather than truncated.
MARKER = "[redacted]"

_T = TypeVar("_T")

#: Characters a credential is actually made of. The excluded characters are
#: separators and brackets, so a replacement never eats the punctuation that
#: follows the value, nor a marker left by an earlier pass.
_VALUE_CHARS = r"[^\s,;\"'&()<>\[\]{}]"

#: A credential body, long enough that ordinary prose and short identifiers are
#: not mistaken for one. Eight characters is the shortest value that is a secret
#: in practice and not an English word.
_SECRET_BODY = _VALUE_CHARS + r"{8,}"

#: Field names that hold a credential. The optional identifier prefix before a
#: match lets ``OPENAI_API_KEY``, ``aws_secret_access_key`` and ``access_token``
#: be recognised by the suffix they end in.
_FIELD = (
    r"api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token"
    r"|client[_-]?secret|token|secret|password|passwd|authorization|key"
)
_NAME = r"(?:[A-Za-z0-9]+[_-])*(?:" + _FIELD + r")"

#: Shapes that identify a credential by itself, used to decide whether a URL
#: username is a credential rather than an account name.
_PREFIXED_KEY = re.compile(
    r"(?i)^(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|ASIA)")
_JWT = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")

#: A replacement is either literal text (with group references) or a function of
#: the match, for a shape that keeps part of what it matched.
_Replacement = str | Callable[[re.Match[str]], str]


def _looks_like_credential(text: str) -> bool:
    """Whether a URL username is itself a credential rather than an account name.

    A prefixed key and a JWT are unambiguous. Otherwise the value has to have a
    credential body's length and carry a digit or an upper-case letter, so an
    ordinary account name (``user_name_here``) survives.
    """
    if _PREFIXED_KEY.match(text) or _JWT.fullmatch(text):
        return True
    if not re.fullmatch(_SECRET_BODY, text):
        return False
    return any(char.isdigit() or char.isupper() for char in text)


def _mask_userinfo(match: re.Match[str]) -> str:
    """``scheme://user:password@`` keeps the scheme and an ordinary username.

    A username identifies which account the URL belongs to and is not the
    secret; a password, a userinfo that is a bare token, or a username that is
    itself credential-shaped is.
    """
    scheme, userinfo = match.group(1), match.group(2)
    if ":" in userinfo:
        username = userinfo.split(":", 1)[0]
        kept = MARKER if _looks_like_credential(username) else username
        return f"{scheme}{kept}:{MARKER}@"
    if _looks_like_credential(userinfo):
        return f"{scheme}{MARKER}@"
    return f"{scheme}{userinfo}@"


def _mask_quoted_assignment(match: re.Match[str]) -> str:
    """Keep the quoted field name, separator and value quote; drop the value."""
    return (f"{match['q']}{match['name']}{match['q']}"
            f"{match['sep']}{match['vq']}{MARKER}{match['vq']}")


#: Credential shapes, applied in order. Each replacement keeps the part that
#: names the credential — its prefix, its field name, its scheme — and drops the
#: body, so a reader can tell what kind of value was withheld.
_SHAPES: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    # A PEM private-key block spans lines and has no value boundary inside it.
    (re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
        r"-----END [A-Z0-9 ]*PRIVATE KEY-----", re.DOTALL),
     MARKER),
    # A key block cut off before its END line is still a key: redact the rest.
    (re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*", re.DOTALL),
     MARKER),
    # ``Authorization: Bearer <token>``: keep the scheme, drop the token.
    (re.compile(r"(?i)\b(bearer)([ \t]+)" + _SECRET_BODY), rf"\1\2{MARKER}"),
    # ``Authorization: Basic <base64>``: keep the scheme, drop the credentials.
    (re.compile(r"(?i)\b(basic)([ \t]+)" + _SECRET_BODY), rf"\1\2{MARKER}"),
    # Keys named by their prefix. The prefix stays, so a reader can tell an
    # Anthropic key from a GitHub token; nothing after it survives.
    (re.compile(r"\b(sk-)[A-Za-z0-9_-]{8,}"), rf"\1{MARKER}"),
    (re.compile(r"\b(gh[pousr]_)[A-Za-z0-9]{8,}"), rf"\1{MARKER}"),
    (re.compile(r"\b(github_pat_)[A-Za-z0-9_]{8,}"), rf"\1{MARKER}"),
    (re.compile(r"\b(xox[baprs]-)[A-Za-z0-9-]{8,}"), rf"\1{MARKER}"),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{12,}"), rf"\1{MARKER}"),
    # A bare JSON Web Token has its own three-part shape.
    (re.compile(
        r"\beyJ[A-Za-z0-9_-]{2,}\.eyJ[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{2,}"),
     MARKER),
    # A quoted JSON or config field: keep the field name and quotes, replace
    # only the value. Both quote styles are accepted independently.
    (re.compile(
        r"(?i)(?P<q>[\"'])(?P<name>" + _NAME + r")(?P=q)"
        r"(?P<sep>[ \t]*:[ \t]*)(?P<vq>[\"'])"
        r"(?:(?!(?P=vq))(?:\\.|[^\\\n])){8,}(?P=vq)"),
     _mask_quoted_assignment),
    # An assignment to a field whose name says it holds a credential. The field
    # name and the separator stay; the value has to be eight characters or
    # more, so a boolean, a short identifier or a sentence in a `reason=` field
    # is left alone. An identifier prefix such as ``OPENAI_`` is part of the
    # field name, and ``:``, ``=`` and whitespace all separate name from value.
    (re.compile(
        r"(?i)(?<![A-Za-z0-9])(" + _NAME + r")"
        r"([ \t]*=[ \t]*|[ \t]*:[ \t]*|[ \t]+)" + _SECRET_BODY),
     rf"\1\2{MARKER}"),
    # A URL that carries a credential in its userinfo.
    (re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@"), _mask_userinfo),
)


def redact_secrets(text: str) -> str:
    """The same text with credential-shaped values replaced by :data:`MARKER`."""
    if not text:
        return text
    redacted = text
    for pattern, replacement in _SHAPES:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def _redact_exception(exc: BaseException) -> None:
    """Replace credential-shaped text in an exception's message.

    The exception keeps its type and identity, so a caller can still tell what
    failed; only the message quoted by an interpreter traceback is masked.
    """
    exc.args = tuple(
        redact_secrets(arg) if isinstance(arg, str) else arg
        for arg in exc.args)


class _Capture(io.StringIO):
    """An in-memory capture that keeps the destination's encoding.

    Rendering chooses ASCII fallbacks from the stream's encoding; a redirection
    buffer must not look like a non-UTF-8 console, or a UTF-8 terminal would
    lose its box-drawing output after redaction.
    """

    def __init__(self, destination):
        super().__init__()
        self._encoding = getattr(destination, "encoding", None) or "utf-8"

    @property
    def encoding(self):
        return self._encoding


@contextlib.contextmanager
def redacted_stdout() -> Iterator[None]:
    """Send everything printed inside the block to stdout and stderr, redacted.

    A report is assembled from adapter output, formatted rows and a summary
    panel, and a credential may sit in any of them. Filtering both streams once
    at the boundary covers every one of those — including a field a later change
    adds and a ``print_error`` message — instead of relying on each print site
    to remember the call.

    The captured text is written in a ``finally`` block, so a report that raises
    halfway still reaches the terminal, redacted, before the error propagates.
    An exception is reported through the same ``print_error`` convention as the
    rest of the CLI, its message is redacted in place, and it is re-raised
    unchanged in type so the command still fails.
    """
    out_stream, err_stream = sys.stdout, sys.stderr
    out_buffer, err_buffer = _Capture(out_stream), _Capture(err_stream)
    try:
        with contextlib.redirect_stdout(out_buffer), \
                contextlib.redirect_stderr(err_buffer):
            try:
                yield
            except Exception as exc:
                from .ui import print_error

                print_error(f"{type(exc).__name__}: {exc}")
                _redact_exception(exc)
                raise
    finally:
        out_stream.write(redact_secrets(out_buffer.getvalue()))
        err_stream.write(redact_secrets(err_buffer.getvalue()))


def redacts_output(command: Callable[..., _T]) -> Callable[..., _T]:
    """Run a command that prints a diagnostics report with its output redacted."""
    @functools.wraps(command)
    def run(*args: object, **kwargs: object) -> _T:
        with redacted_stdout():
            return command(*args, **kwargs)

    return run
