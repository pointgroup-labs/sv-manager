# Changelog

## 2.0.0 (unreleased)

A rewrite. `make migrate` takes over a validator set up by v1; v1 stays at the tag `latest`.

- `make deploy`, `activate`, `restart` and `status`.
- Client `jito`; block builders `native`, `jito` and `gravity`. Others are data files.
- A running validator is never restarted or switched to a new version by `make deploy`.
