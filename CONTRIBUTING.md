# Contributing

Thanks for helping out. A few rules keep main releasable.

## Setup

Branch off `main` and open a pull request into `main`. Once per clone, run:

```sh
bash scripts/install-tools.sh
bash scripts/install-hooks.sh
```

## The gate

`scripts/local-ci.sh` is the gate. The pre-push hook runs it, and CI runs the same script on every pull request. Run it by hand any time. Never push with `--no-verify`.

## Changes

- Tests ship in the same pull request as the change they cover.
- A change people will notice adds a fragment, `changelog.d/<slug>.<added|changed|fixed|removed|security>.md`, holding the bullet as it should read in `CHANGELOG.md`. A change with no visible effect carries a `Changelog: none` trailer in its commit message instead.
- Commit subjects are lowercase and imperative, for example `fix retry delay on rate limit`.
- Dependency updates go in one package per pull request, after reading the release notes and the published code diff.
