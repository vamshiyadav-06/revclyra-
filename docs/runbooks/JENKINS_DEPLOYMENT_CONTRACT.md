# Jenkins deployment contract

What a Jenkins job may rely on when it deploys Revclyra. No Jenkinsfile exists yet; this describes the interface it should use.

**Entrypoint:** `scripts/deploy.sh`. `scripts/production/deploy.sh` is the same procedure with `--no-pull --backup encrypted`.

```bash
cd /opt/clyptus/app && DEPLOY_BACKUP=encrypted BACKUP_ENCRYPTION_KEY_FILE=/etc/clyptus/backup.key \
  bash scripts/deploy.sh --commit <full 40-character commit id>
```

Run it **on the production server** as the deploy user (over SSH, or on an agent on that server). It never asks a question.

## Before calling it (Jenkins' responsibility)

1. Resolve the branch to a full commit id once, and use that id everywhere.
2. Require every job of the GitHub workflow `CI` to be `success` for exactly that commit, and the commit to be on `main`:
   `gh api repos/<owner>/<repo>/commits/<sha>/check-runs`. Missing, cancelled and skipped runs are not success.
   **The script does not check CI.**
3. Ask a person for approval when the release contains a migration (new files in `backend/migrations/versions/`): it cannot be
   rolled back automatically.

## Exit status

| Code | Meaning | Production now | Jenkins |
| --- | --- | --- | --- |
| 0 | Deployed; health and smoke checks passed | New release | Success |
| 1 | Failed before the application was replaced | Previous release, untouched | Fail. Safe to retry after fixing the cause |
| 20 | New release failed; previous one restored and verified | Previous release | Fail and notify. Do not retry the same commit |
| 21 | Manual action needed: the database was migrated, or there is no earlier release | New, failing release | Fail and **page**. Never retry automatically |
| 22 | New release failed and restoring the previous one failed | Unknown | Fail and **page** |
| 64 | Wrong usage | Unchanged | Fix the job |
| 75 | Another deployment or rollback is running | Unchanged | Retry later |

Any other status (for example 137 or a lost connection) means that the script was killed: read the release record.

## What it guarantees

| Requirement | How |
| --- | --- |
| Exact commit | `--commit` fetches it if missing, checks it out detached and continues with **that commit's** scripts. A dirty tree is refused |
| Immutable images | A new tag per attempt (`prod-<commit>-<time>-<random>`). Image ids are recorded; a rollback refuses an overwritten tag |
| Locking | `.deploy/production-deploy.lock`, shared with `scripts/rollback.sh`. Still set `disableConcurrentBuilds()` |
| Verified backup | Always before the migration. A failed backup stops the deployment. Exception: an encrypted backup of a database without tables is skipped |
| Health | All three application containers run the new tag and are healthy, then the public HTTPS smoke test |
| Rollback | Automatic only when the schema is unchanged. The job still fails |
| Logs | No secret is printed. Application logs go to `.deploy/releases/<tag>.log` (0600) because they can hold user data: do not archive them |

**Release record:** `.deploy/releases/<tag>.json` holds the commit, image ids, previous release, schema before and after, backup, failed
step, rollback result and exit status. `.deploy/production-image-tag` is the last release that passed every check.

## Job settings

- **The server must reach its own public address**, because the smoke test uses it. Behind NAT without a return route, set
  `SMOKE_RESOLVE_IP=127.0.0.1`; otherwise a healthy release fails its smoke test and is rolled back.
- `--commit` leaves the server's checkout detached. Always pass a commit; the default `git pull` does not work there any more until
  someone runs `git checkout <branch>`.
- Time limit: at least 60 minutes. A first build takes 10-20 minutes, the health check up to 5, the first certificate up to 3.
- Aborting sends SIGTERM: the script still restores the previous release if it had started the new one. Leave it a few minutes
  before a hard kill. After a hard kill, the next deployment reports the interrupted one.
- Keep `.env`, the backup key and provider keys on the server, not in Jenkins. Jenkins needs only the SSH key of the deploy user.
- Optional sign-in check: `SMOKE_EMAIL` and `SMOKE_PASSWORD` from the Jenkins credential store. One attempt per deployment; five wrong
  passwords lock the account.
- Optional: `DEPLOY_HEALTH_TIMEOUT` (seconds, default 300), `DEPLOY_SMOKE_ATTEMPTS` (default 12; 36 on a first deployment).

## Limits

- Images are built on the server from the commit that CI tested, not pulled as the artifact CI built. Base images are pinned, but operating
  system packages are refreshed at build time. A registry would close this gap.
- A backup upload that fails is only a warning: the verified copy on the server is enough to recover this deployment. Monitor uploads.
- Old release images are not removed (accepted risk OPS-07).
