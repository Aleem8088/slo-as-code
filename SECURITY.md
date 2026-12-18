# Security

This is a personal portfolio project, but I still want to hear about problems.

If you find a security issue (for example, a spec that makes the generator emit
PromQL or YAML it should not, or a weakness in the workflows or the image),
please report it privately through GitHub's
[private vulnerability reporting](https://github.com/Aleem8088/slo-as-code/security/advisories/new)
rather than opening a public issue. I will reply as soon as I can.

Only the latest commit on `main` and the latest release tag are maintained.

The compose demo under `deploy/compose` is for local use only: Grafana allows
anonymous read access and every port is published on 127.0.0.1. Do not expose it.
