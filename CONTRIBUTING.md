# Contributing

Thank you for your interest. Bug reports, documentation fixes and pull requests are welcome. For general questions,
write to info@kgspin.pro.

## Code of conduct

This project follows the Contributor Covenant 2.1, as kgspin-core does; see kgspin-core's
[CODE_OF_CONDUCT.md](https://github.com/kgspin/kgspin-core/blob/main/CODE_OF_CONDUCT.md). To report unacceptable
behaviour, write to **info@kgspin.pro**.

## Licence of contributions

This project is licensed under the Apache License, Version 2.0. By contributing, you agree that your contribution is
licensed under the same licence (Apache-2.0 section 5). There is **no contributor licence agreement (CLA)**.

Example documents you add must be redistributable and must name no real company or person.

## Developer Certificate of Origin (DCO)

Every commit must be signed off to certify the Developer Certificate of Origin 1.1
(https://developercertificate.org/). Sign off with:

```bash
git commit -s
```

which adds this line to the commit message, using your real name and an e-mail address you control:

```
Signed-off-by: Your Name <your.email@example.org>
```

Pull requests with unsigned commits cannot be merged. To sign off commits you already made:
`git rebase --signoff <base>`, then force-push your branch.

## Setting up

```bash
git clone https://github.com/kgspin/kgspin-mcp.git && cd kgspin-mcp
python -m venv .venv && . .venv/bin/activate
pip install kgspin -e ".[dev]"
```

## Running the tests

```bash
python -m pytest            # unit tests; no model is loaded
python -m pytest -m slow    # end to end over stdio with the real engine
ruff check .
```

The two slow tests need the models downloaded once (`kgspin-quickstart --allow-model-download`); they never download
them themselves and are skipped when they are missing.

All kept tests must pass before a pull request is merged. If you change behaviour, add or update a test.

## Pull requests

- Keep each pull request to one change, with a short description of what and why.
- Do not commit credentials, personal data, model weights, or data you do not have the right to redistribute.
- Extraction behaviour belongs in kgspin-core and bundle data in kgspin-blueprint; this server only calls them.

## Reporting security issues

Do not open a public issue. Follow [SECURITY.md](SECURITY.md).
