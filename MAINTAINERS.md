# Maintainers

Repowise is maintained by a small team. Maintainers review and merge pull
requests, triage issues and help contributors get changes in.

| Name | GitHub | Role |
|------|--------|------|
| Raghav Chamadiya | @RaghavChamadiya | Co-founder, lead maintainer, releases |
| Swati Ahuja | @swati510 | Co-founder, maintainer |
| Aman Goel | @Aman-goel-04 | Maintainer, pull requests and issue triage |

## What maintainers do

- Review contributor pull requests and merge them when they are ready.
- Triage new issues: label them, ask for a reproduction, and link duplicates.
- Keep contributors moving. A pull request should hear back within two
  working days.

## When a pull request is ready to merge

- CI is green.
- The `Repowise review` check has cleared on the latest commit.
- A maintainer has reviewed the change, and every review thread is answered.
- The linked issue is real and the change fixes its cause, not a symptom.
- Docs touched by the change are updated in the same pull request.

Pull requests are squash-merged.

## Changes that need a co-founder's approval

CODEOWNERS routes these to the co-founders automatically:

- CI workflows and repository settings
- dependencies and lockfiles
- releases, version stamps and the changelog
- database migrations
- security scanning, authentication, network guards and plugin loading
- the editor plugins, whose hooks run on users' machines
- the licence and this file

Releases are cut by the lead maintainer.

## Contacting maintainers

Open an issue or comment on your pull request. Please don't ping
maintainers directly about a pull request. Every open pull request is
reviewed in turn. Report security issues privately as described in
[SECURITY.md](.github/SECURITY.md).
