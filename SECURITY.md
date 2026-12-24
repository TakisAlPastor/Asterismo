# Security Policy

## Supported Versions

Security fixes are applied to the latest release on the `main` branch.

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Instead, report them privately using [GitHub Private Vulnerability Reporting](https://github.com/TakisAlPastor/Asterismo/security/advisories/new).

Please include as much of the following as possible:

- A clear description of the vulnerability and its potential impact.
- Steps to reproduce or a minimal proof of concept.
- The Asterismo version, operating system, and distribution format (portable `.zip`, AppImage, `.tar.gz`, or source).

### Areas of Particular Interest

- External binary provisioning and archive extraction (`packaging/binaries.json`, SHA-256 verification, path traversal).
- `.pklz` deserialization safety.
- Local secret handling (`.secrets.json`, API keys, Discord webhooks) and log redaction.
- Subprocess invocation and URL/file input handling.

You can expect an acknowledgment as soon as possible, followed by coordination on a fix and disclosure once verified.
