# Security

## Report a vulnerability

Use [Report a vulnerability](https://github.com/damndone/Arboris/security/advisories/new) on GitHub. If that
page is unavailable, open an issue that asks for a private channel and leave the details out.

Include the version or commit, the steps that reproduce the problem and what an attacker could do. Do not
include API keys or private data.

## Supported versions

Fixes go into the next release. The latest release is the supported version.

## What Arboris protects

- The backend answers only this computer and only the web interface's own address.
- Data rows stay local by default. The provider receives names, labels, summaries and results.
- Changing raw data, exporting and sending data out are approved one at a time.

Details: [security model](README.md#running-locally-the-security-model) and
[trust and records](docs/manual/user/05-trust.md).
