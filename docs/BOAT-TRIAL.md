# boat.dev trial: is it good enough for launch compute?

This runbook measures whether boat.dev virtual machines could be ClearFEA's solver machines at launch, instead of one dedicated server. You run it yourself, on your own boat.dev free trial and on contabo-1. Claude cannot run it: it has no boat account. It was written on 2026-12-01 from boat.dev's documentation as it read that day (https://docs.boat.dev). ADR-147 records why it is built this way.

What it measures, and where the numbers end up:

| Question | Profile or script | Where |
| --- | --- | --- |
| How fast is a boat VM against contabo-1? | `speed` | default sandbox |
| Do more solver threads help? | `threads` | default sandbox |
| How much do two jobs on one VM slow each other? | `pair` | default and small sandboxes |
| How much does the speed vary on shared vCPUs? | `variance`, run at 8 different times over 2 days | default sandbox and contabo-1 (small too, if you like) |
| How long does a new VM take to run its first container, and does a quick resume cost a start? | `infra/boat/coldstart.sh` | your computer |
| Is the iterative solver safe on thin walls? | `thin-coarse` (40 mm mesh), `thin` (40 and 20 mm) | default sandbox, contabo-1 |

At the end `compare.py` writes `worker/benchmarks/solver/boat-trial/REPORT.md`. Its last section tests the proposed thresholds from the assessment of 2026-12-01. They are proposals, not decisions.

**Time and cost.** You type commands for about 3 hours in all, spread over 2 days, and the plan uses about 5 of the trial's 25 compute hours (the table at the end). Nothing is charged if you cancel in step 1 as described.

All commands are for a bash terminal: Terminal on macOS, a Linux terminal, or on Windows an Ubuntu terminal under WSL (`wsl --install` in PowerShell, then open "Ubuntu"). Lines starting with `#` are comments. Each step says whether you type the commands **on your computer** or **on the sandbox** (after `boat ssh`, the prompt shows `user@...`).

## 1. Sign up for the trial without being charged later

The trial terms, as boat.dev's docs state them (pages `free-trial`, `billing`, `limits`, `faq`):

- The trial lasts **7 days, then Stripe charges the plan** you picked at checkout. Checkout asks for a card; there is no free tier without one.
- During the trial you get **25 compute hours** in all (stopping, resuming and forking do not reset them), **2 sandboxes at once**, sizes **small** (2 vCPU, 4 GB) and **default** (4 vCPU, 8 GB) only, an **auto-stop of at most 2 hours** that you cannot turn off, and **5 starts a minute, 25 an hour, 75 a day**. You cannot save snapshots.
- Creating, forking and resuming a sandbox each count as a start. A resume that gets the kept machine back does not.
- **Cancel in the Stripe portal**: the trial runs on to its end date and then ends, with no charge. (**Cancel trial** in Dashboard > Billing ends it at once, also with no charge, but stops your sandboxes.) After a cancel there is no second trial.
- An extra start above the limits "needs a first payment"; during the trial the wallet pays only for the AI proxy, and auto top-up does not work.

Steps, **on your computer**:

1. Install the CLI: `curl -fsSL https://boat.dev/install | sh`, then open a new terminal. It opens your browser to sign in and then to checkout. Pick the smallest plan ($20 a month), since that is what the trial would turn into.
2. Cancel the renewal now, so the trial ends by itself: run `boat billing portal`, and in the Stripe page that opens choose **Cancel plan** (or cancel subscription) and confirm. The trial keeps running until its end date.
3. Make extra starts fail and keep auto top-up off:

   ```
   boat billing extra-starts fail
   boat wallet auto-top-up off
   ```

4. Check it, and install `jq` if the first line says "command not found" (macOS: `brew install jq`; Ubuntu or WSL: `sudo apt install -y jq`):

   ```
   boat limits --json | jq '{canStart, nextStartDollars, keepGoing, starts}'
   boat billing
   ```

   `keepGoing.mode` should say `fail`, and `boat billing` should show the trial's end date with no renewal. If either does not, stop here and ask in the thread.

## 2. Get the repository onto your computer

Either clone it (`git clone https://github.com/shubhs650/ClearFEA.git && cd ClearFEA && git checkout bench/boat-trial`; use `main` once this branch is merged), or on GitHub pick the branch, **Code** → **Download ZIP**, unzip it and `cd` into the folder. Every command below that starts with `bash infra/...` or `python3 worker/...` runs in this folder.

## 3. Create the two sandboxes

**On your computer.** Both are created with the trial's longest auto-stop, 2 hours. Write down the two IDs it prints (they start with `bx_`); every later step uses them.

```
DEFAULT=$(boat new --type default --ttl 7200 --name clearfea-bench-default --json | jq -r 'select(.event == "ready") | .id')
SMALL=$(boat new --type small --ttl 7200 --name clearfea-bench-small --json | jq -r 'select(.event == "ready") | .id')
echo "DEFAULT=$DEFAULT SMALL=$SMALL"
```

In a new terminal later, set them again first: `DEFAULT=bx_...` and `SMALL=bx_...` with your IDs.

## 4. Copy the repository into both

**On your computer**, from the folder that holds the repository folder (one level up from step 2; `ClearFEA` is that folder's name, `ClearFEA-bench-boat-trial` if it came from a ZIP):

```
cd ..
boat push "$DEFAULT" ClearFEA --to /home/user/clearfea
boat push "$SMALL" ClearFEA --to /home/user/clearfea
cd ClearFEA
```

## 5. Build the worker image in each sandbox

The image is built from the repository's own `worker/Dockerfile`, the one the deploy uses, with every version pinned (CalculiX with PaStiX, Gmsh), so its solver is the same build contabo-1 runs. It needs no secret: it downloads only public base images and source code. It took 6 minutes from scratch on 4 cores in Claude's sandbox; expect about 10 minutes on default and 20 on small.

**On your computer**, start both builds; they go on when you close the terminal:

```
boat ssh "$DEFAULT" -- 'cd /home/user/clearfea && nohup docker build --build-context spec=packages/spec -t clearfea-worker:current worker > /home/user/image-build.log 2>&1 &'
boat ssh "$SMALL" -- 'cd /home/user/clearfea && nohup docker build --build-context spec=packages/spec -t clearfea-worker:current worker > /home/user/image-build.log 2>&1 &'
```

After 10 to 20 minutes, check each (repeat until it lists `clearfea-worker current`):

```
boat ssh "$DEFAULT" -- 'tail -n 2 /home/user/image-build.log; docker image ls clearfea-worker'
boat ssh "$SMALL" -- 'tail -n 2 /home/user/image-build.log; docker image ls clearfea-worker'
```

If `boat ssh ... -- '...'` prints an error about the command, use the interactive form instead: `boat ssh "$DEFAULT"`, then type the part between the quotes, then `exit`.

**Does it survive a stop?** boat.dev's docs list tagged Docker images among what a stop keeps (`snapshots/whats-saved`), and a stopped sandbox keeps its disk for at least 14 days. The benchmark refuses to start without the image and says so; if that ever happens after a resume, run this step again for that sandbox.

**Another way, the exact image contabo-1 runs** (needs about 1 GB of upload from your computer): `ssh root@157.173.108.58 'docker save clearfea-worker:current | gzip -1' > worker-image.tar.gz`, then `boat scp worker-image.tar.gz "$DEFAULT":/home/user/` and `boat ssh "$DEFAULT" -- 'gunzip -c /home/user/worker-image.tar.gz | docker load && rm /home/user/worker-image.tar.gz'`. The archive holds no secret: the VPS's tokens live in `/etc/clearfea/manager.env`, never in the image. Delete `worker-image.tar.gz` afterwards.

## 6. Check the kit: the smoke profile (2 minutes each)

**On your computer:**

```
boat ssh "$DEFAULT" -- 'cd /home/user/clearfea && sudo bash infra/vps/benchmark.sh run --profile smoke --out /home/user/bench --label boat-default'
boat ssh "$SMALL" -- 'cd /home/user/clearfea && sudo bash infra/vps/benchmark.sh run --profile smoke --out /home/user/bench --label boat-small'
```

Each ends with `profile smoke finished, 15 of 15 cases done, 0 not`. If not, copy the last 30 lines into the thread and stop.

## 7. The main run (about 45 minutes on default, 10 on small)

Start both; they run in the background, so you may close the terminal:

```
boat ssh "$DEFAULT" -- 'cd /home/user/clearfea && sudo bash infra/vps/benchmark.sh start --profile speed,threads,pair,thin-coarse,variance --out /home/user/bench --label boat-default'
boat ssh "$SMALL" -- 'cd /home/user/clearfea && sudo bash infra/vps/benchmark.sh start --profile pair,variance --out /home/user/bench --label boat-small'
```

Progress, any time:

```
boat ssh "$DEFAULT" -- 'cd /home/user/clearfea && sudo bash infra/vps/benchmark.sh status --profile speed,threads,pair,thin-coarse,variance --out /home/user/bench'
```

What to expect: `speed` takes about 25 minutes, and its last case (PaStiX at 100,000 ten-node elements, about 6.9 GiB) may run out of the 7 GB it is given; that outcome is recorded either way. In `thin-coarse` the iterative solver is stopped at ten times PaStiX's time if it has not finished (it needed 14 times in Claude's sandbox); that is recorded as `time_limit`, a result, not a failure.

A sandbox stops by itself 2 hours after it was created or last resumed. If one stopped before its profiles finished (`status` shows fewer cases than it should), resume it and start the same command again: finished cases are skipped.

```
boat resume "$DEFAULT"
```

When both say `Not running` and every profile shows all its cases, stop them (the disks are kept):

```
boat stop "$DEFAULT" --yes
boat stop "$SMALL" --yes
```

## 8. Variance at different times (7 more sessions, about 6 minutes each)

Speed on shared vCPUs depends on what the neighbours do, so the `variance` profile (one PaStiX solve six times in a row) must run at different times of day. Step 7 was the first session. Run 7 more on the default sandbox: 3 more today and 4 tomorrow, spread over the day (for example early morning, midday, evening and late night your time). Each is:

```
boat resume "$DEFAULT"
boat ssh "$DEFAULT" -- 'cd /home/user/clearfea && sudo bash infra/vps/benchmark.sh run --profile variance --out /home/user/bench --label boat-default'
boat stop "$DEFAULT" --yes
```

It ends with `6 of 6 cases done`. Do the same on contabo-1 at about the same times (step 10). The small sandbox is optional here: the same three lines with `$SMALL` and `--label boat-small`.

## 9. Cold start, from your computer (about 70 minutes, under 1 compute hour)

`infra/boat/coldstart.sh` creates sandboxes with the boat CLI and times them: 5 small and 5 default ones, each from create to ready, to `docker info` answering, and to a first container process having started; then one default sandbox stopped and resumed 3 times after 1 minute and 3 times after 12 minutes, each time noting the seconds to ready, whether the machine and its address were kept, and whether the day's starts dropped. It needs at most 17 starts and spaces them at least 15 seconds apart. It deletes every sandbox it created, also when it fails or you press Ctrl-C, and gives each a 15-minute auto-stop so a lost one stops by itself.

Both benchmark sandboxes must be stopped first (the trial allows 2 at once). **On your computer**, in the repository folder:

```
boat stop "$DEFAULT" --yes; boat stop "$SMALL" --yes
bash infra/boat/coldstart.sh --plan
bash infra/boat/coldstart.sh --out coldstart.json
```

It prints the plan and the starts left, refuses to run if an extra start could be charged or too few starts are left, and asks you to type `yes`. Keep the terminal open until it says `Done`. On macOS it needs `perl` for its clock (built in) and `jq`.

## 10. contabo-1: variance and the thin model

These run on the live VPS, so first **pause the queue**: on the admin dashboard's **Overview**, **Pause the queue**. The variance profile uses CPU 0, which belongs to the solve lane, and the thin profile needs 17 GB, the solve lane's memory; a live job beside either would slow both and could run the VPS out of memory. The runner also waits for a running job to end before each case. **Resume the queue** when the step is done; a variance session takes about 4 minutes, the thin profile about 30.

Once, **on your computer**, copy the repository folder to the VPS (as in `docs/DEPLOYMENT.md` 4.3):

```
scp -r ../ClearFEA root@157.173.108.58:clearfea-src
```

The thin model, once (pause the queue first):

```
ssh root@157.173.108.58 'bash clearfea-src/infra/vps/benchmark.sh start --profile thin --memory 17g --out /var/lib/clearfea-benchmark-trial --label contabo-1'
ssh root@157.173.108.58 'bash clearfea-src/infra/vps/benchmark.sh status --profile thin --out /var/lib/clearfea-benchmark-trial'
```

When `status` says `Not running` and `thin: 7 cases finished`, resume the queue.

Variance, 8 times at about the times of step 8 (pause the queue, run, resume the queue):

```
ssh root@157.173.108.58 'bash clearfea-src/infra/vps/benchmark.sh run --profile variance --out /var/lib/clearfea-benchmark-trial --label contabo-1'
```

## 11. Copy the results back and make the report

**On your computer**, in the repository folder:

```
boat resume "$DEFAULT"; boat resume "$SMALL"
T=worker/benchmarks/solver/boat-trial
mkdir -p $T/boat-default $T/boat-small $T/contabo-1
boat scp --recursive "$DEFAULT":/home/user/bench/results $T/boat-default/
boat scp --recursive "$SMALL":/home/user/bench/results $T/boat-small/
scp -r root@157.173.108.58:/var/lib/clearfea-benchmark-trial/results $T/contabo-1/
mv coldstart.json $T/
python3 worker/benchmarks/solver/compare.py --results $T/boat-default $T/boat-small $T/contabo-1 --coldstart $T/coldstart.json
```

It writes `worker/benchmarks/solver/boat-trial/REPORT.md` (Python 3.10 or later; nothing to install). Then either attach that folder, zipped, to the thread and ask for it to be committed, or commit it yourself:

```
git checkout -b bench/boat-trial-results origin/main
git add worker/benchmarks/solver/boat-trial
git commit -s -m "Add the boat.dev trial results"
git push -u origin bench/boat-trial-results
```

and open a pull request from that branch on GitHub.

## 12. Clean up

**On your computer:**

```
boat delete "$DEFAULT" --yes
boat delete "$SMALL" --yes
boat list --all
ssh root@157.173.108.58 'rm -rf clearfea-src /var/lib/clearfea-benchmark-trial'
```

`boat list --all` should list nothing of yours (a delete removes the sandbox and its snapshots for good). Make sure the dashboard's queue is resumed. In `boat billing`, the trial should still say it ends without renewal; it ends by itself on its end date.

## Compute hours

Counted as the hours each sandbox runs, whatever its size (the docs do not say whether small counts at half):

| Step | default | small |
| --- | --- | --- |
| 3 to 6: create, copy, build the image, smoke | 0.3 | 0.4 |
| 7: main run | 0.8 | 0.2 |
| 8: 7 variance sessions of about 6 minutes | 0.7 | (0.7 if done) |
| 9: cold start | under 1, both sizes |  |
| Time spent typing between commands, reruns | about 1.5 |  |
| **In all** | **about 5 of 25** (6 with the small variance sessions) |  |

Starts: 2 creates, about 10 resumes and at most 17 for the cold start, inside the 75 a day even if all fall on one day.

## When something goes wrong

| What you see | What to do |
| --- | --- |
| `the image clearfea-worker:current is not loaded` | Step 5 again for that sandbox. |
| `Docker does not answer` | Wait 10 seconds and run the same command again (Docker starts a few seconds after the sandbox). |
| `429` or `rate_limited` from boat | A start limit is full; wait for the time it names. |
| A profile shows `failed` in `status` | Start it again (failed cases are retried). If it fails twice, copy the last 30 lines of `/home/user/bench/benchmark.log` into the thread. |
| `coldstart: an extra start could be charged` | Step 1.3 again. |

## How the kit is built (for whoever changes it)

- `infra/vps/benchmark.sh` with `--profile` runs on any Ubuntu host with Docker and no `/etc/clearfea/manager.env`; without it, the VPS benchmark of M12.6 runs exactly as before. Options: `--profile NAME[,NAME]`, `--out DIR`, `--image IMAGE` (default `clearfea-worker:current`), `--label HOST`, `--cpus`, `--memory`, `--second-cpu`. Each case runs in its own container, pinned and limited, with the image frozen under a tag of its own while the run lasts. The profiles and their pinning are at the top of its profile section.
- `worker/benchmarks/solver/trial.py` times one solve or mesh job with its CPU seconds and the steal share of its CPUs (`/proc/stat`) for `variance` and `pair`; `thin.py` makes, meshes and solves the thin-walled cylinder through the worker's own import, mesher and deck generator; `compare.py` writes the report (standard library only). Their arithmetic is tested in `worker/tests/test_boat_trial.py`.
- `infra/boat/coldstart.sh` and `probe.sh` run from the laptop. The boat commands and JSON fields they use are the documented ones: `boat new --type --ttl --name --json` (its `ready` event's `id`), `boat ssh ID -- bash -s < file`, `boat stop --yes`, `boat info --json` (`.sandbox.state`, `stopped`, or `archived` as the API says), `boat resume`, `boat delete --yes`, and `boat limits --json` (`keepGoing.mode`, `startLimitsWithWallet`, `nextStartDollars`, `canStart`, `starts.day.remaining`).
- An example: the smoke profile as run in Claude's sandbox, with its report, is in `worker/benchmarks/solver/boat-trial/example/`.
