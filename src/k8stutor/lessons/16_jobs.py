from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, fail, pod_state, pods_for, require
from k8stutor.shop import write_file


def job_state(k, job: dict) -> str:
    name = job["metadata"]["name"]
    for c in dig(job, "status.conditions", []):
        if c["type"] == "Failed" and c["status"] == "True":
            return f"Job `{name}` failed: {c.get('reason')} ({c.get('message', '')})."
    pods = pods_for(k, f"job-name={name}")
    detail = " " + pod_state(pods[-1]) if pods else ""
    return f"Job `{name}` has {dig(job, 'status.succeeded', 0)} successful completion(s) so far.{detail}"


def require_job_complete(k, name: str) -> dict:
    job = require(k, "job", name)
    want = dig(job, "spec.completions", 1)
    if dig(job, "status.succeeded", 0) < want:
        fail(job_state(k, job) + " Wait and check again.")
    return job


def check_countdown(k):
    job = require_job_complete(k, "countdown")
    if not container(job)["image"].startswith("busybox"):
        fail(f"Job `countdown` uses image `{container(job)['image']}`; use `busybox:1.37`.")
    return "Job `countdown` ran to completion."


def last_line(k):
    pods = pods_for(k, "job-name=countdown")
    if pods:
        lines = k.logs(pods[0]["metadata"]["name"]).strip().splitlines()
        if lines:
            return [lines[-1]]
    return ["liftoff"]


def check_batch(k):
    job = require(k, "job", "batch")
    if dig(job, "spec.completions") != 6:
        fail(f"Job `batch` has completions={dig(job, 'spec.completions')}; it should be 6.")
    if dig(job, "spec.parallelism") != 2:
        fail(f"Job `batch` has parallelism={dig(job, 'spec.parallelism')}; it should be 2.")
    require_job_complete(k, "batch")
    return "Six completions, two at a time."


def check_heartbeat(k):
    cj = require(k, "cronjob", "heartbeat")
    sched = dig(cj, "spec.schedule")
    if " ".join(sched.split()) != "*/5 * * * *":
        fail(f"CronJob `heartbeat` has schedule `{sched}`; it should run every five minutes: `*/5 * * * *`.")
    image = container(cj)["image"]
    if not image.startswith("busybox"):
        fail(f"CronJob `heartbeat` uses image `{image}`; use `busybox:1.37`.")
    return "CronJob `heartbeat` is scheduled."


def check_manual(k):
    require(k, "cronjob", "heartbeat")
    jobs = [
        j for j in k.list("jobs")
        if dig(j, "metadata.annotations", {}).get("cronjob.kubernetes.io/instantiate") == "manual"
    ]
    if not jobs:
        fail("No Job created from the CronJob yet. Use `kubectl create job --from=cronjob/heartbeat <name>`.")
    done = [j for j in jobs if dig(j, "status.succeeded", 0) >= 1]
    if not done:
        fail(job_state(k, jobs[0]) + " Wait and check again.")
    return f"Job `{done[0]['metadata']['name']}` ran from the CronJob's template."


BATCH_YAML = """
apiVersion: batch/v1
kind: Job
metadata:
  name: batch
spec:
  completions: 6
  parallelism: 2
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: work
          image: busybox:1.37
          command: ["sh", "-c", "echo working on $(hostname); sleep 3"]
"""

FLAKY_SETUP = """
kubectl apply -f - <<'EOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: flaky
spec:
  backoffLimit: 1
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: work
          image: busybox:1.37
          command: ["sh", "-c", "echo 'cannot reach backup server' >&2; exit 1"]
EOF
"""

LESSON = Lesson(
    title="Jobs and CronJobs",
    summary="batch work that runs to completion",
    namespace="jobs",
    steps=[
        Page(
            title="Work that finishes",
            text="""
            Deployments (lesson @n:deployments@) keep processes running forever. Plenty of work
            should run **once and finish**: a database migration, a backup, a report.
            A **Job** runs Pods until a given number of them **exit 0**.

            - A failed Pod (non-zero exit) is retried, up to `backoffLimit` times, with
              growing delays.
            - Job Pods need `restartPolicy: Never` (retry with a new Pod) or `OnFailure`
              (restart the container in place). The default `Always` is not allowed.
            - Finished Pods are kept (status `Completed`) so that you can read their
              logs, until the Job is deleted or its `ttlSecondsAfterFinished` expires.

            A **CronJob** is a Job factory: on a cron schedule, it creates a Job from a
            template.

            ```diagram
            CronJob heartbeat   schedule "*/5 * * * *"
               │ every 5 minutes, creates
               ▼
            Job heartbeat-29061440   wants 1 Pod to exit 0
               │
               ├─▶ Pod …-x7k2q  ✖ exit 1  retry after 10s
               ├─▶ Pod …-p9d4m  ✖ exit 1  retry after 20s
               └─▶ Pod …-c3v8n  ✔ exit 0  Job Complete

            More failures than backoffLimit: the Job is Failed
            ```
            """,
        ),
        Quiz(
            title="Predict: a finished Pod",
            text="""
            Before the next step: a Job runs a Pod that counts down and exits with code
            0. Will the Job controller start it again, like a ReplicaSet would? (yes or
            no)
            """,
            answers=["no", "n"],
            explain="""
            No. A Job counts successful completions, not running Pods. One success is
            all this Job asks for.
            """,
        ),
        Task(
            title="Run a Job",
            text="""
            Create a Job imperatively and watch its Pod go to `Completed`:

            ```
            kubectl create job countdown --image=busybox:1.37 -- sh -c 'for i in 5 4 3 2 1; do echo $i; sleep 1; done; echo liftoff'
            kubectl get pods -l job-name=countdown -w
            ```
            """,
            check=check_countdown,
            solution="""
kubectl create job countdown --image=busybox:1.37 -- sh -c 'for i in 5 4 3 2 1; do echo $i; sleep 1; done; echo liftoff'
kubectl wait --for=condition=Complete job/countdown --timeout=90s
""",
            hints=["Copy the `kubectl create job` command exactly, including the `--` before `sh`."],
        ),
        Quiz(
            title="Read a finished Job's output",
            text="""
            The Pod has exited, but its logs are still there. `kubectl logs` accepts a
            Job and picks its Pod for you:

            ```
            kubectl logs job/countdown
            ```

            What is the last line it printed?
            """,
            answers=last_line,
            hints=["The command ends with `echo ...`."],
            explain="""
            `kubectl get job countdown` shows COMPLETIONS `1/1` and the DURATION. The
            Job object stays until you delete it. Set `ttlSecondsAfterFinished` in the
            spec to have finished Jobs cleaned up automatically.
            """,
        ),
        Task(
            title="Write a Job",
            revision=2,
            text="""
            Your `countdown` Job already has a manifest in the cluster. Look at it for the
            shape: a Job wraps a Pod template, just like a Deployment.

            ```
            kubectl create job demo --image=busybox:1.37 --dry-run=client -o yaml -- date
            ```

            Now write `batch.yaml`: a Job named `batch` with work that has to be done **6
            times**, by **2 Pods at a time** (like `xargs -P 2`). Each Pod runs
            `busybox:1.37` with this command:

            ```
            sh -c 'echo working on $(hostname); sleep 3'
            ```

            `kubectl explain job.spec` has the two fields you need. Watch the Pods start in
            pairs with `kubectl get pods -l job-name=batch -w`.
            """,
            check=check_batch,
            solution=write_file("batch.yaml", BATCH_YAML) + "kubectl apply -f batch.yaml\nkubectl wait --for=condition=Complete job/batch --timeout=150s",
            hints=[
                "The fields are `completions` and `parallelism`, directly under `spec`.",
                "The API refuses a Job without `restartPolicy`. It belongs to the Pod, next to `containers`.",
                "A Job's Pod template cannot be changed after creation. If `apply` complains, `kubectl delete job batch` first.",
            ],
            timeout=180,
        ),
        Quiz(
            title="When a Job keeps failing",
            text="""
            A Job named `flaky` just appeared. Its command always exits 1. Watch Pods
            fail and get retried, then look at the Job (it takes 10 to 20 seconds to
            give up):

            ```
            kubectl get pods -l job-name=flaky -w
            kubectl logs -l job-name=flaky
            kubectl describe job flaky
            ```

            Once the Job has given up, `describe` shows a condition with a **reason**
            (also in `kubectl get job flaky -o yaml`, under `status.conditions`). What
            is the reason?
            """,
            setup=FLAKY_SETUP,
            answers=["BackoffLimitExceeded"],
            hints=["It is one CamelCase word that mentions the backoff limit."],
            explain="""
            `backoffLimit: 1` allowed one retry, with an exponential delay (10 s, 20 s,
            40 s, ...). Failed Pods are kept so that you can read their logs. That is
            how you find out *why*, here "cannot reach backup server".
            """,
        ),
        Page(
            title="Cron syntax",
            text="""
            CronJob schedules use the same five fields as crontab:

            ```diagram
            ┌───────── minute (0-59)
            │ ┌─────── hour (0-23)
            │ │ ┌───── day of month (1-31)
            │ │ │ ┌─── month (1-12)
            │ │ │ │ ┌─ day of week (0-6, Sunday = 0)
            * * * * *
            ```

            `0 3 * * *` runs daily at 03:00. `*/15 * * * *` runs every 15 minutes. The
            time zone is the controller's (UTC here) unless you set `spec.timeZone`,
            for example `Europe/Stockholm`.

            Differences from cron on a server:

            - `concurrencyPolicy` decides what happens if the previous run is still
              going: `Allow`, `Forbid` (skip this run), or `Replace`.
            - `successfulJobsHistoryLimit` and `failedJobsHistoryLimit` limit how many
              old Jobs are kept.
            - `suspend: true` pauses the schedule without deleting anything.
            """,
        ),
        Task(
            title="Create a CronJob",
            text="""
            Create a CronJob named `heartbeat` that runs `date` every five minutes:

            ```
            kubectl create cronjob heartbeat --image=busybox:1.37 --schedule='*/5 * * * *' -- date
            kubectl get cronjob heartbeat -o yaml
            ```

            Quote the schedule, or the shell expands the `*` characters into file names.

            In the YAML, look at how it is nested. A CronJob contains a Job, which contains
            a Pod: `spec.jobTemplate.spec.template.spec`. You write one yourself when the
            shop gets its backup.
            """,
            check=check_heartbeat,
            solution="kubectl create cronjob heartbeat --image=busybox:1.37 --schedule='*/5 * * * *' -- date",
            hints=["Quote the schedule: `--schedule='*/5 * * * *'`."],
        ),
        Task(
            title="Run it now",
            text="""
            Waiting five minutes to test a CronJob is tedious. Create a Job from its
            template right away:

            ```
            kubectl create job heartbeat-test --from=cronjob/heartbeat
            kubectl logs job/heartbeat-test
            ```

            This is the Kubernetes equivalent of running the cron command by hand
            before trusting the schedule.
            """,
            check=check_manual,
            solution="""
kubectl create job heartbeat-test --from=cronjob/heartbeat
kubectl wait --for=condition=Complete job/heartbeat-test --timeout=90s
""",
            hints=["`kubectl create job heartbeat-test --from=cronjob/heartbeat`"],
        ),
        Page(
            title="How this connects",
            text="""
            Jobs use the same **owns** pattern as Deployments, but for work that
            finishes:

            ```diagram
             Deployment ━━owns━━▶ ReplicaSet ━━owns━━▶ Pods   keep N running forever
             CronJob    ━━owns━━▶ Job        ━━owns━━▶ Pods   run until N succeed
            ```

            The Job controller counts **completions** instead of running Pods, and
            retries failed Pods up to `backoffLimit`. The CronJob controller is just
            another loop: on schedule, create a Job, and clean up old ones per the
            history limits.
            """,
        ),
        Quiz(
            title="Recall: the middle layer",
            text="""
            A CronJob creates Pods through a middle layer. Which kind of object?
            """,
            answers=["job", "jobs", "a job"],
            explain="""
            A Job, which owns the Pods.
            """,
        ),
        Quiz(
            title="Recall: the other middle layer",
            text="""
            A Deployment also creates its Pods through a middle layer. Which kind of object?
            """,
            answers=["replicaset", "replicasets", "rs", "replica set", "a replicaset"],
            explain="""
            A ReplicaSet. Same shape, different goal: keep running versus run to
            completion.
            """,
        ),
    ],
)
