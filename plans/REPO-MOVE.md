# Move the repository to hw-offload

Moves `mihakralj/vyos-ls1046a-build` to `hw-offload/vyos-ls1046a-build`. The
repository and directory names stay the same. On the build VM one checkout,
`/mnt/builds/vyos-ls1046a-build`, holds all branches.

Rules that hold throughout:

- Never create a repository or fork at `mihakralj/vyos-ls1046a-build` again. That
  deletes GitHub's redirects, and installed routers read their update feed through them.
- Do not start while a build runs or a release candidate waits for promotion. A
  promotion bundle records the repository name and is refused under another one.

```bash
OLD=mihakralj/vyos-ls1046a-build
NEW=hw-offload/vyos-ls1046a-build
B=/mnt/builds
RUNNER=$B/vyos-ls1046a-actions-runner
SAVE=$HOME/repo-move; mkdir -p "$SAVE"
```

## 1. Prepare

1. The commits that make builds independent of the owner and path
   (`tests/test_repo_move.py`) are on `rolling`, `trixie` and `main`. Merge
   `rolling` into `main` and wait for its scan to pass.
2. Publish a release from that code. Routers running it recognize feeds under both owners.
3. In the `hw-offload` organization settings:
   - Member privileges: set base permissions to **Read**. The current value,
     Write, would let every member push to this repository.
   - Actions > General: allow the actions this repository uses, and read and write
     workflow permissions.
   - Leave the organization's own runner closed to public repositories. It runs on
     the same VM, and two runners there would build at the same time.
4. Record the current settings and confirm that nothing runs:

```bash
gh run list -R $OLD --limit 20 --json status --jq '[.[]|select(.status!="completed")]|length'   # must be 0
for id in $(gh api repos/$OLD/rulesets --jq '.[].id'); do gh api repos/$OLD/rulesets/$id; done > "$SAVE/rulesets.json"
gh api repos/$OLD/environments > "$SAVE/environments.json"
gh variable list -R $OLD > "$SAVE/variables.txt"
gh secret list -R $OLD | cut -f1 > "$SAVE/secrets.txt"
gh api repos/$OLD/collaborators --jq '.[]|[.login,.role_name]|@tsv' > "$SAVE/collaborators.txt"
git clone --mirror https://github.com/$OLD.git "$SAVE/mirror.git"
```

## 2. Stop the runner and transfer

GitHub does not document what happens to a repository runner in a transfer, so
remove it first and register it again.

```bash
cd $RUNNER
sudo ./svc.sh stop && sudo ./svc.sh uninstall
./config.sh remove --token "$(gh api -X POST repos/$OLD/actions/runners/remove-token --jq .token)"
gh api -X POST repos/$OLD/transfer -f new_owner=hw-offload
until [ "$(gh api repos/$NEW --jq .full_name 2>/dev/null)" = "$NEW" ]; do sleep 5; done
```

## 3. Check what moved

GitHub documents that issues, releases, webhooks, secrets and collaborators move.
It does not document rulesets, environments or variables, so compare each one:

```bash
for id in $(gh api repos/$NEW/rulesets --jq '.[].id'); do gh api repos/$NEW/rulesets/$id; done | diff "$SAVE/rulesets.json" -
gh api repos/$NEW/environments | diff "$SAVE/environments.json" -
gh variable list -R $NEW | diff "$SAVE/variables.txt" -
gh secret list -R $NEW | cut -f1 | diff "$SAVE/secrets.txt" -
gh api repos/$NEW/collaborators --jq '.[]|[.login,.role_name]|@tsv' | diff "$SAVE/collaborators.txt" -
gh api repos/$NEW/actions/permissions/workflow
```

IDs, URLs and timestamps may differ. These must not: the three rulesets are
active, `frontier-release` still has its required reviewer and `main` branch
limit, and `FRONTIER_PAIRED_PUBLISH` keeps its value. **Set that variable to
`false` until step 7 passes.**

## 4. Register the runner and update the checkout

```bash
cd $RUNNER
./config.sh --unattended --url https://github.com/$NEW --name arm64-runner-v7 \
  --labels ARM64-runner2 --work _work \
  --token "$(gh api -X POST repos/$NEW/actions/runners/registration-token --jq .token)"
sudo ./svc.sh install vyos && sudo ./svc.sh start
gh api repos/$NEW/actions/runners --jq '.runners[]|[.name,.status]|@tsv'

git -C $B/vyos-ls1046a-build remote set-url origin https://github.com/$NEW.git
git -C $B/vyos-ls1046a-build fetch origin
```

Keep the runner's name and label: the workflows look for both. Its `_work/_tool`
directory holds the kernel and vyos-1x caches and stays in place. Register
`arm64-runner-spark` again on its own machine if it is still needed.

On other clones and machines, run the same `git remote set-url`.

## 5. Reconnect the services

| Service | Action | If skipped |
|---|---|---|
| SonarQube | See below | The scan on `main` fails, and that blocks a release |
| `RUNNER_PAT` | A fine-grained token must be reissued for `hw-offload`; a classic one keeps working if the organization allows it | Builds still run, but start the VM and wait 45 seconds first |
| Codacy | Install on `hw-offload`; try "Update repository" to keep history; renew the token if uploads fail | Uploads fail; advisory only |
| CodeRabbit | Install on `hw-offload`; keep usage billing off | Reviews drop to the limited free tier |
| DeepSource, Semgrep Cloud, GitClear | Install or reconnect on `hw-offload` | No results |
| OpenSSF Scorecard | None; badge follows the new URL | |
| Azure, Discord, signing keys | None; stored as repository secrets | |

SonarQube can rebind a project only within one organization, so create a new one:

1. On sonarqube.us, import the `hw-offload` organization and this repository.
2. Turn on secretless analysis for GitHub Actions; turn off Automatic Analysis.
3. Make a token that can read the project and store it as `SONAR_GATE_TOKEN`.
4. Store the new names. No commit is needed for the scans:

```bash
gh variable set SONAR_ORGANIZATION -R $NEW -b <organization key>
gh variable set SONAR_PROJECT_KEY -R $NEW -b <project key>
```

History does not carry over as far as SonarQube documents. A new project may have
no gate result until its second analysis, so expect the first run to fail.

## 6. Switch the links

Old links redirect, so this is not urgent. Run on `rolling`, commit, then
`git switch trixie` and repeat:

```bash
git grep -lz 'mihakralj/vyos-ls1046a-build' -- '*.md' .github bin board \
    ':!plans' ':!arch' ':!specs' ':!decomp' |
  xargs -0 sed -i 's#mihakralj/vyos-ls1046a-build#hw-offload/vyos-ls1046a-build#g'
```

- Leave `data/vyos-1x-077-*.patch` alone; it must list both owners. `version*.json`
  changes with the next release.
- Put the new SonarQube names in `sonar-project.properties` and the README badges,
  and the new Codacy badge in the README.
- `gh attestation verify --repo` checks the owner recorded at signing time. Images
  published before the move may need the old name. Their Minisign signatures are
  unaffected.

## 7. Prove it

Run in this order and stop at the first failure:

```bash
gh workflow run verify-assembled.yml -R $NEW --ref rolling
gh workflow run verify-assembled.yml -R $NEW --ref trixie
gh workflow run verify-assembled.yml -R $NEW --ref main -f sonarcloud=true
gh workflow run "VyOS LS1046A build (self-hosted)" -R $NEW --ref rolling
gh workflow run "VyOS LS1046A build (self-hosted)" -R $NEW --ref trixie
for u in https://raw.githubusercontent.com/$OLD/refs/heads/main/version.json \
         https://raw.githubusercontent.com/$OLD/refs/heads/trixie/version-trixie.json \
         https://github.com/$OLD/releases/latest/download/version.json \
         https://github.com/$OLD/releases/latest/download/version-trixie.json; do
  curl -sL -o /dev/null -w '%{http_code} %{url_effective}\n' "$u"; done          # all 200
```

On a router that still has the old feed URL, run the update check and confirm that
it names an image of its own channel. Then set `FRONTIER_PAIRED_PUBLISH` back to
its saved value.

## Going back

Before step 6 the move is reversible: transfer the repository back to `mihakralj`,
register the runner there, set `origin` back and delete the two `SONAR_*`
variables. Restore refs from `$SAVE/mirror.git` only if they were lost.
