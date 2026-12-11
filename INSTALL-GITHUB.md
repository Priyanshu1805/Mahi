# MAHI GitHub repository and updates

Official repository: <https://github.com/Priyanshu1805/Mahi>

MAHI updates from the GitHub repository that owns your checkout. You do not need
to download a ZIP file for every release.

## One-time install from GitHub

Install Git for Windows from <https://git-scm.com/download/win>, then clone the
repository instead of downloading a ZIP:

```powershell
cd C:\Users\Priyanshu\Desktop
git clone https://github.com/Priyanshu1805/Mahi.git Mahi
cd Mahi
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```

`mahi setup --yes` downloads the free local models and Python packages. The only
manual Windows step remains microphone permission.

## If MAHI is already installed from a ZIP

Keep the old folder as a backup, clone the GitHub repository beside it, and copy
your local settings and media into the clone:

```powershell
cd C:\Users\Priyanshu\Desktop
git clone https://github.com/Priyanshu1805/Mahi.git Mahi-git
```

Copy these from the old folder into `Mahi-git` when they exist:

- `.env`
- `config\config.toml` (only if you customized it)
- `input\`
- `assets\library\`
- `models\` and `tools\` (or run `mahi setup --yes` again)
- `data\mahi.db` (your task history)

Then run from `Mahi-git`:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```

You can delete the old folder after you verify the new checkout works.

## Check for an update

```powershell
mahi check-update
mahi check-update --json
```

MAHI fetches the configured remote branch, compares commits, and reports:

- the local and remote commit and version
- how many commits behind the local checkout is
- whether the working tree is dirty
- the backup folder

The command exits `1` when Git, the remote, or the network is unavailable. It
exits `0` when the check completed, even when MAHI is already current.

## Apply an update

```powershell
mahi update
```

Or confirm non-interactively:

```powershell
mahi update --yes
```

The update sequence is:

1. Fetch the configured remote branch.
2. Refuse to continue when local changes would be overwritten, unless `--force`
   is supplied.
3. Create a timestamped backup in `data\backups\` before changing any file.
4. Fast-forward the Git checkout. MAHI never creates a merge commit.
5. Run `python -m pip install --upgrade -e .` and
   `python -m pip install --upgrade -r requirements.txt`.
6. Report the old/new commit and version and remind you to restart MAHI.

Skip dependency upgrades only when you need to:

```powershell
mahi update --yes --no-deps
```

Use `--force` only after making your own backup:

```powershell
mahi update --yes --force
```

## Backups

Backups are ZIP files containing source, configuration, and `.env` when present.
They deliberately exclude models, tools, renders, caches, and the task database.

```text
data\backups\mahi-before-update-20261211-191437Z.zip
```

The newest five are kept by default. Change this in `config\config.toml`:

```toml
[update]
enabled = true
remote = "origin"
branch = "main"
backup_dir = "data/backups"
backup_keep = 5
upgrade_dependencies = true
require_clean_tree = true
```

To restore a backup, close MAHI, copy the ZIP somewhere safe, extract it over the
checkout, and run `mahi doctor`. Restoring source files does not restore Git
history; use `git log` and `git checkout <commit>` for that.

## Configure the remote and branch

The defaults are `origin` and `main`. To use a different remote or branch:

```toml
[update]
remote = "upstream"
branch = "release"
```

Or set environment variables:

```powershell
$env:MAHI_UPDATE_REMOTE = "origin"
$env:MAHI_UPDATE_BRANCH = "main"
```

If the remote is missing, add it once:

```powershell
git remote add origin https://github.com/Priyanshu1805/Mahi.git
git remote -v
```

## First push from the development computer

GitHub needs a credential with **Contents: Read and write** permission. Use
GitHub CLI, Git Credential Manager, or a personal access token.

```powershell
git remote set-url origin https://github.com/Priyanshu1805/Mahi.git
git push -u origin main
```

If the repository already contains a README commit, rebase first:

```powershell
git pull --rebase origin main
git push -u origin main
```

If GitHub says `Permission ... denied` or `Password authentication is not supported`,
refresh the Git credential:

```powershell
gh auth login
gh auth setup-git
git push -u origin main
```

For a fine-grained personal access token, grant **Contents: Read and write** on
`Priyanshu1805/Mahi`, then use it as the Git password when prompted.

MAHI never pushes, creates releases, or changes your GitHub account. Updates are
pull-only.

## Release packaging workflow

The repository includes:

- `.github/workflows/ci.yml` — lint and tests on pushes and pull requests.
- `.github/workflows/release.yml` — runs lint/tests, builds the archive, and
  publishes a GitHub Release when a `v*` tag is pushed.
- `scripts/build_release.py` — builds `dist/Mahi.zip`, `dist/Mahi.zip.sha256`,
  and `dist/MANIFEST.json` locally or in CI.

Create a release:

```powershell
git tag v3.0.1
git push origin v3.0.1
```

GitHub Actions publishes the ZIP, checksum, and manifest. Normal users still use
`mahi update`; the ZIP is for first installs, offline machines, and audits.

## Troubleshooting

### "Git is not installed"

Install Git for Windows, reopen PowerShell, and run `git --version`.

### "Git remote 'origin' is not configured"

Add the repository URL with `git remote add origin ...`, then run
`mahi check-update` again.

### "Local changes would be overwritten"

Commit or stash your changes:

```powershell
git status
git add .
git commit -m "Save local changes"
mahi update --yes
```

If you intentionally want to keep uncommitted changes and accept the risk:

```powershell
mahi update --yes --force
```

### "The local branch has commits that are not on the remote"

MAHI only fast-forwards. Rebase or merge your local commits first:

```powershell
git pull --rebase origin main
mahi update --yes
```

### Dependency upgrade failed

The code update already succeeded and the backup path is printed. Fix the pip
error, then rerun:

```powershell
mahi setup --yes
```

Or skip dependency upgrades on the next update:

```powershell
mahi update --yes --no-deps
```

### Update succeeded but MAHI still runs old code

Close the dashboard and any running Python process, reopen PowerShell, and run
`mahi --version` and `mahi doctor`. The dashboard imports code at process start.
