# Security Policy

## Reporting a vulnerability

Please report security issues through GitHub Security Advisories for this
repository. Avoid posting secrets or personal data in public issues.

Include affected versions, reproduction steps, and impact. Do not publish
credentials or personal data in an issue.

## Supported scope

Security fixes prioritize the CLI, plan JSON parser, report renderer, public
catalog loader, and GitHub Actions workflows.

## Privacy

The CLI must not upload workspace files or plan JSON. AWS credential-free
pricing downloads only the public catalog over HTTPS. Secrets found in plan
fixture values must be redacted before reporting.
