# How we work tonight

Submissions lock at **10:00 PM**. We stop changing code at **9:30 PM**.

## Who owns what

Only edit your own files. Ask in the group chat before touching someone else's.

| Who | Files |
|---|---|
| Service (teammate + Puku) | `SPEC.md`, `replay.py`, all service code, `requirements.txt` |
| Checker and review | `checker/` |
| Hosting, video, submission | `README.md`, `.env.example`, host settings |

## First time

1. Accept the GitHub invitation (email, or github.com/notifications).
2. GitHub Desktop: File > Clone repository > pick `night-watch`.
   Or: `git clone <repo url>`
3. Copy `.env.example` to `.env` and put your key in it. Never commit `.env`.

## Every time (small commits, every 15-20 minutes)

1. **Pull** before you start.
2. Work, then check that it runs.
3. **Commit** with a message that says what changed.
4. **Pull** again, then **push**.

In a terminal:

    git pull --rebase
    git add <your files>
    git commit -m "Add hold capacity per hour"
    git pull --rebase
    git push

We all work on `main`. If you get a conflict you don't understand, stop and ask. Never force-push.

## Testing

    python checker/check.py http://localhost:8000 --only night0
    python checker/check.py http://localhost:8000

When something fails, paste only the failing lines to the person who owns the service.

## Before submitting

- [ ] 9:30: code frozen, host's automatic deploys turned off
- [ ] Checker run against the live URL
- [ ] No TODO left in `README.md`
- [ ] Commit hash of the deployed version copied (`git rev-parse HEAD`)
- [ ] Form sent by 9:45: live URL, repo link, commit hash, video
- [ ] After 10:00 PM: make the repo public (or share it with the organizers)
- [ ] No commits, no redeploys after 10:00 PM. Service stays up until 14 December, 10:00 PM.
