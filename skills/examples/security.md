# Security review (qa, reviewer)

Check the change against this list and report each item as pass, fail or not applicable, with the file and line.

- Input from users, URLs, headers and files is validated on the server; nothing trusts the client.
- Queries are parameterized; no string-built SQL, shell commands or HTML from user input.
- Every new or changed endpoint checks authentication and that the caller may access that specific record.
- No secrets, tokens or credentials in code, tests, logs, error messages or fixtures.
- Errors shown to users do not leak stack traces, internal paths or other users' data.
- New dependencies: named, pinned in the lockfile, and needed; flag anything unmaintained.
- For QA: add or run at least one negative test (unauthorized access, invalid input) per changed endpoint and report
  its real output. A check you could not run is reported as not run, never as passed.
