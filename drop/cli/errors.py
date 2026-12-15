"""The CLI's errors and exit codes: a contract, since Claude Code reads both (spec §7)."""

EXIT_OK, EXIT_USAGE, EXIT_NOT_FOUND, EXIT_AUTH, EXIT_UNREACHABLE, EXIT_REFUSED, EXIT_TIMEOUT, \
    EXIT_INTERRUPTED = 0, 1, 2, 3, 4, 5, 6, 130

ENROLL_HINT = "Get a code in the web app (Settings → Add a machine), then run: drop enroll CODE"
DOCTOR_HINT = "Run drop doctor."


class CliError(Exception):
    """A failure to report as `{"ok": false, "error": {code, message, hint}}` and exit with."""

    def __init__(self, code: str, message: str, *, exit_code: int, hint: str | None = None,
                 details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.hint = hint
        # The server's extra fields on its error (such as `roots`), for a caller to word a hint
        # from; never printed as they are.
        self.details = details or {}

    def as_json(self) -> dict[str, str | None]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


def not_enrolled() -> CliError:
    return CliError("not_enrolled", "This machine is not enrolled with a Drop server.",
                    exit_code=EXIT_AUTH, hint=ENROLL_HINT)


# status -> (exit code, code and message when the body has no error object)
_BY_STATUS = {
    400: (EXIT_USAGE, "bad_request", "The server could not use this request."),
    401: (EXIT_AUTH, "bad_token", "The server did not accept this machine's token."),
    403: (EXIT_AUTH, "forbidden", "The server refused this request."),
    404: (EXIT_NOT_FOUND, "not_found", "There is nothing here."),
    409: (EXIT_REFUSED, "conflict", "The server refused this request."),
    413: (EXIT_REFUSED, "too_large", "The server refused this request as too large."),
    415: (EXIT_REFUSED, "bad_content_type", "The server refused this request."),
    422: (EXIT_USAGE, "bad_request", "The server could not use this request."),
    426: (EXIT_REFUSED, "client_too_old", "This client is older than the server accepts."),
    429: (EXIT_REFUSED, "too_many_requests", "Too many requests. Wait and try again."),
    507: (EXIT_REFUSED, "quota_exceeded", "The server has no room for this."),
}


def error_from_response(status: int, body: object) -> CliError:
    """The `CliError` for an HTTP error answer; code and message come from the body when it has
    the server's error shape. 507 (no room) is a refusal, any other 5xx means unreachable (4),
    any other 4xx a refusal (5)."""
    if status in _BY_STATUS:
        exit_code, code, message = _BY_STATUS[status]
    elif status >= 500:
        exit_code, code, message = EXIT_UNREACHABLE, "server_error", "The server failed."
    else:
        exit_code, code, message = EXIT_REFUSED, "refused", "The server refused this request."
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        if isinstance(error.get("code"), str) and error["code"]:
            code = error["code"]
        if isinstance(error.get("message"), str) and error["message"]:
            message = error["message"]
    hint = {401: ENROLL_HINT}.get(status, DOCTOR_HINT if exit_code == EXIT_UNREACHABLE else None)
    details = {k: v for k, v in error.items() if k not in ("code", "message")} \
        if isinstance(error, dict) else None
    return CliError(code, message, exit_code=exit_code, hint=hint, details=details)
