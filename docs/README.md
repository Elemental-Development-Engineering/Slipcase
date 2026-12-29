# Slipcase documentation

An index of everything under `docs/`, grouped by what you are trying to do. The project README is
[../README.md](../README.md).

## Run Slipcase

| Document | Read it to |
|---|---|
| [install.md](install.md) | Install Slipcase: one command, one link (start here) |
| [deployment.md](deployment.md) | The reference: what the installer does, the manual install; agent tokens and `slipcasectl`; MCP; optional AI; provider keys; network profiles and HTTPS for phones; upgrades; backup, restore and disaster recovery; configuration reference; troubleshooting and common errors; privacy and security |
| [guides/garage-agent-hermes.md](guides/garage-agent-hermes.md) | See a real install: the maintainer's home server, with a non-default port, Tailscale for phones, an AI agent on the same machine and backup copies on a NAS |
| [resilience.md](resilience.md) | See what happens to your data when a provider, the disk, the database or a process fails |
| [performance.md](performance.md) | See the measured search, scan, job-queue, concurrency and idle-memory results at 10,000 Works / 20,000 Holdings (`make perf` regenerates it) |
| [concurrency.md](concurrency.md) | Understand request threads, the SQLite write lock and what a busy database looks like |
| [../CHANGELOG.md](../CHANGELOG.md) | See what changed in each release |

## Use it with agents

| Document | Read it to |
|---|---|
| [agent-guide.md](agent-guide.md) | Learn the data model, tools, scopes and rules for changing the catalog (it is also served at `GET /api/v1/agent-guide` and `slipcase://agent-guide`) |
| [agent-tools.json](agent-tools.json) | See the exact JSON schema of every MCP tool |
| [agent-sample-tasks.md](agent-sample-tasks.md) | Check that an agent can do real work from the written material alone (acceptance scenario 18) |
| [../clients/slipcasectl/README.md](../clients/slipcasectl/README.md) | Use the `slipcasectl` command-line client |
| [../clients/agent-skill/slipcase/SKILL.md](../clients/agent-skill/slipcase/SKILL.md) | Install the agent skill that teaches an agent the catalog's conventions |

## Security and privacy

| Document | Read it to |
|---|---|
| [security.md](security.md) | Understand the security model: actors, permissions, authentication, secrets, threats, outbound policy, audit |
| [security-test-matrix.md](security-test-matrix.md) | Find the test that fails if a given security control breaks |
| [../SECURITY.md](../SECURITY.md) | Report a vulnerability privately |
| [deployment.md §10](deployment.md#10-privacy-and-security) | See what leaves your network and what you must do |

## Understand the design

| Document | Read it to |
|---|---|
| [spec.md](spec.md) | Read the product specification, including the 18 acceptance scenarios |
| [domain-model.md](domain-model.md) | Learn the data model: Works, Releases, Holdings, identifiers, history, and the database tables |
| [api-contract.md](api-contract.md) | Look up the REST API semantics, error codes, MCP rules and the backup and export contract (§15) |
| [adr/](adr/) | Read why each major decision was made (one ADR per decision) |
| [joinery.md](joinery.md) | Verify the embedded Joinery packages and understand which responsibilities stay in Slipcase |
| [implementation-plan.md](implementation-plan.md) | See the milestones M0 to M8 and their tickets |
| [reviews/](reviews/) | Read the independent review record of each milestone |

## Contribute and release

| Document | Read it to |
|---|---|
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Set up a development environment and the ground rules |
| [release.md](release.md) | See how a release is built and verified, and the going-public checklist (maintainers) |
| [acceptance.md](acceptance.md) | See the evidence for each of the eighteen acceptance scenarios, the release security and privacy review, and the release gate status |
| [verification-pending.md](verification-pending.md) | See the checks that need a real device or host, and their recipes and results |
| [follow-ups.md](follow-ups.md) | See the remaining backup, restore, and test follow-ups |
| [guides/release-verification.md](guides/release-verification.md) | Run those checks before a release: the maintainer's rehearsal on the reference host (lab instance, phones, agent, restore drill, load test) |
| [guides/garage-agent-rc-sideload.md](guides/garage-agent-rc-sideload.md) | Install a side-loaded release-candidate bundle on the reference host before v1.0 (maintainers) |
| [../THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) | See the third-party licenses shipped in the image |

## Architecture decision records

[ADR-0001](adr/ADR-0001-greenfield-single-container.md) single container ·
[0002](adr/ADR-0002-work-release-holding.md) Work, Release, Holding ·
[0003](adr/ADR-0003-api-first-ui-cli-mcp.md) API first ·
[0004](adr/ADR-0004-sqlite-and-fts.md) SQLite and FTS ·
[0005](adr/ADR-0005-uncertain-edition-and-provenance.md) uncertain editions and provenance ·
[0006](adr/ADR-0006-agent-permissions-and-proposal-policy.md) agent permissions and proposals ·
[0007](adr/ADR-0007-image-storage-and-backups.md) image storage and backups ·
[0008](adr/ADR-0008-mobile-https-and-scanner.md) mobile HTTPS and scanner ·
[0009](adr/ADR-0009-mcp-sdk-compatibility.md) MCP SDK ·
[0010](adr/ADR-0010-distribution-config-and-first-run.md) distribution and first run ·
[0011](adr/ADR-0011-agent-transport-sponsorship-and-onboarding.md) agent transport and onboarding ·
[0012](adr/ADR-0012-barcode-decoder-selection.md) barcode decoder ·
[0013](adr/ADR-0013-ai-endpoint-and-outbound.md) AI endpoint and outbound policy ·
[0014](adr/ADR-0014-automatic-https.md) automatic HTTPS (superseded) ·
[the M0 decisions brief](adr/0000-m0-decisions-brief.md)
