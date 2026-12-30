from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, pod_ready, pod_state, pods_for, require, require_applied,
    require_pod_ready,
)
from k8stutor.shop import DB_IMAGE, DB_SECRET, DB_YAML, PART_3, write_file

ORDERS = 250

ORDERS_SQL = f"""
CREATE TABLE orders (id integer PRIMARY KEY, customer text NOT NULL, amount numeric NOT NULL);
INSERT INTO orders SELECT i, 'customer-' || i, (i * 37) % 900 + 100 FROM generate_series(1, {ORDERS}) AS i;
"""

BACKUP_YAML = f"""
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: backups
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
---
apiVersion: batch/v1
kind: CronJob
metadata:
  name: db-backup
spec:
  schedule: "30 2 * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      template:
        metadata:
          labels:
            app: shop
            tier: backup
        spec:
          restartPolicy: Never
          volumes:
            - name: backups
              persistentVolumeClaim:
                claimName: backups
          containers:
            - name: dump
              image: {DB_IMAGE}
              command: ["sh", "-c", "pg_dump -h db -U postgres shop > /backups/shop-$(date +%F-%H%M%S).sql"]
              env:
                - name: PGPASSWORD
                  valueFrom:
                    secretKeyRef:
                      name: db-secret
                      key: POSTGRES_PASSWORD
              volumeMounts:
                - name: backups
                  mountPath: /backups
"""

SHELL_YAML = f"""
apiVersion: v1
kind: Pod
metadata:
  name: backup-shell
  labels:
    app: shop
    tier: backup
spec:
  volumes:
    - name: backups
      persistentVolumeClaim:
        claimName: backups
  containers:
    - name: shell
      image: {DB_IMAGE}
      command: ["sleep", "infinity"]
      env:
        - name: PGPASSWORD
          valueFrom:
            secretKeyRef:
              name: db-secret
              key: POSTGRES_PASSWORD
      volumeMounts:
        - name: backups
          mountPath: /backups
"""

# Never destroy anything before there is a backup to restore from.
HAS_BACKUP = """
kubectl exec backup-shell -- sh -c 'grep -lq "^COPY public.orders" /backups/*' 2>/dev/null \\
  || { echo "There is no backup of the orders yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }
"""

DROP = HAS_BACKUP + """
kubectl exec db-0 -- psql -U postgres -d shop -c 'DROP TABLE IF EXISTS orders'
"""

LOSE_ALL = HAS_BACKUP + """
uid=$(kubectl get statefulset db -o jsonpath='{.metadata.uid}')
claim=$(kubectl get statefulset db -o jsonpath='{.spec.volumeClaimTemplates[0].metadata.name}')
kubectl create configmap db-lost --from-literal=uid="$uid" --dry-run=client -o yaml | kubectl apply -f -
kubectl delete statefulset db --wait=true
kubectl wait --for=delete pod/db-0 --timeout=60s
kubectl delete pvc "$claim-db-0" --wait=true
"""

RESTORE = """kubectl exec backup-shell -- sh -c 'psql -v ON_ERROR_STOP=1 -h db -U postgres -d shop -f "$(ls -t /backups/*.sql | head -1)"'"""


def sql(k, query: str) -> tuple[int, str]:
    """Run a query over the network, through Service db, with the password from the Secret."""
    script = f'PGPASSWORD="$POSTGRES_PASSWORD" psql -h db -U postgres -d shop -tAc "{query}"'
    return k.exec("db-0", "sh", "-c", script)


def order_count(k) -> int:
    rc, out = sql(k, "select count(*) from orders")
    return int(out) if rc == 0 and out.isdigit() else -1


def check_db(k):
    s = require(k, "statefulset", "db", what="StatefulSet")
    require_applied(s, "db.yaml")
    c = container(s)
    if not c["image"].startswith("postgres:"):
        fail(f"StatefulSet `db` runs `{c['image']}`; it should run `{DB_IMAGE}`.")
    got = labels(s["spec"]["template"])
    if got.get("app") != "shop" or got.get("tier") != "db":
        fail(f"The Pod gets the labels `{got}`; it should have `app=shop` and `tier=db`.")
    env = {e["name"]: e for e in c.get("env", [])}
    if env.get("POSTGRES_PASSWORD", {}).get("value"):
        fail("The password is written in the manifest. Take it from the Secret `db-secret` instead.")
    require(k, "secret", "db-secret")
    mounts = [m["mountPath"].rstrip("/") for m in c.get("volumeMounts", [])]
    if not dig(s, "spec.volumeClaimTemplates") or "/var/lib/postgresql" not in mounts:
        fail(f"The database has no storage of its own at `/var/lib/postgresql` (mounted: {mounts or 'nothing'}). Anything it stores is lost with the Pod.")
    if not c.get("readinessProbe"):
        fail("The container has no `readinessProbe`.")
    pod = k.get("pod", "db-0")
    if not pod or not pod_ready(pod):
        logs = k.logs("db-0")[-200:] if pod else ""
        fail((pod_state(pod) if pod else "Pod `db-0` does not exist yet.") + (f" Its log ends with: {logs}" if logs else ""))
    require(k, "service", "db")
    rc, out = sql(k, "select 1")
    if rc != 0:
        fail(f"The database runs, but it can't be used as `postgres` on `db:5432`, database `shop`: {out[-200:]}")
    return "PostgreSQL answers on `db:5432`, and its data is on a disk of its own."


def check_orders(k):
    check_db(k)
    n = order_count(k)
    if n != ORDERS:
        fail(f"The database has {'no table `orders`' if n < 0 else f'{n} orders'}; there should be {ORDERS} orders.")
    return f"The database holds {ORDERS} orders."


def check_backup(k):
    require(k, "pvc", "backups", what="PersistentVolumeClaim")
    cj = require(k, "cronjob", "db-backup", what="CronJob")
    require_applied(cj, "backup.yaml")
    if cj["spec"]["schedule"].split() != ["30", "2", "*", "*", "*"]:
        fail(f"The schedule is `{cj['spec']['schedule']}`; every night at 02:30 is `30 2 * * *`.")
    if dig(cj, "spec.concurrencyPolicy") != "Forbid":
        fail("If one backup is still running, the next should not start. Which `concurrencyPolicy` does that?")
    template = dig(cj, "spec.jobTemplate.spec.template", {})
    if labels(template).get("tier") != "backup" or labels(template).get("app") != "shop":
        fail("The backup's Pods should have the labels `app=shop` and `tier=backup`. They go in the innermost template.")
    claims = [dig(v, "persistentVolumeClaim.claimName") for v in dig(template, "spec.volumes", [])]
    if "backups" not in claims:
        fail("The backup's Pod does not use the claim `backups`.")
    return "The backup is scheduled. Whether it works, you find out in the next step."


def check_dump(k):
    check_backup(k)
    jobs = [j for j in k.list("jobs") if any(o.get("name") == "db-backup" for o in j["metadata"].get("ownerReferences", []))]
    if not jobs:
        fail("The CronJob has not run yet. Start it by hand: `kubectl create job <name> --from=cronjob/db-backup`.")
    if not any(dig(j, "status.succeeded", 0) for j in jobs):
        name = jobs[-1]["metadata"]["name"]
        pods = pods_for(k, f"job-name={name}")
        fail(f"Job `{name}` has not succeeded. " + (pod_state(pods[-1]) if pods else "") + f" Read `kubectl logs job/{name}`.")
    require_pod_ready(k, "backup-shell")
    rc, out = k.exec("backup-shell", "sh", "-c", 'grep -l "^COPY public.orders" /backups/*')
    if rc != 0:
        _, files = k.exec("backup-shell", "ls", "-l", "/backups")
        fail(f"No file in `/backups` contains the orders. In there: {files[-200:]}")
    return f"`{out.split()[-1]}` contains the orders."


def check_rebuilt(k):
    s = require(k, "statefulset", "db", what="StatefulSet")
    marker = k.get("configmap", "db-lost")
    if marker and dig(marker, "data.uid") == s["metadata"]["uid"]:
        fail("This is still the old database. Reopen this step, or check the tutor's message above.")
    check_orders(k)
    return f"All {ORDERS} orders are back, in a new database on a new disk."


LESSON = Lesson(
    title="The shop, part 4: a database",
    summary="PostgreSQL, a nightly backup, and two disasters",
    namespace="shop",
    workdir="shop",
    setup=PART_3,
    files={"orders.sql": ORDERS_SQL},
    steps=[
        Page(
            title="What the shop needs next",
            text="""
            The shop needs somewhere to keep its orders. You run PostgreSQL with one replica,
            and make up for the missing copies with backups:

            ```diagram
             api ──▶ Service db ──▶ Pod db-0 ──▶ its disk
                                       ▲
                        every night    │ pg_dump
             CronJob db-backup ──▶ Pod ┘
                                       └──▶ another disk: backups
            ```

            Then you lose the data, twice. The first time only the orders, the second time
            the whole database with its disk. A backup that has never been restored is only
            a hope.

            Everything goes in the same `shop` directory as before.
            """,
        ),
        Task(
            title="Goal: a database",
            text=f"""
            Write `db.yaml` and apply it:

            - A StatefulSet `db` with 1 Pod of `{DB_IMAGE}`, labelled `app=shop` and
              `tier=db`.
            - Its own `1Gi` of storage, at `/var/lib/postgresql`.
            - The image is set up with environment variables: `POSTGRES_DB` is `shop`, and
              `POSTGRES_PASSWORD` comes from a Secret `db-secret`, which you create with a
              password of your choice.
            - It gets traffic only when the command `pg_isready -U postgres` succeeds.
            - Other Pods reach it at `db:5432`.

            Test it:

            ```
            kubectl exec db-0 -- psql -U postgres -d shop -c 'select 1'
            ```
            """,
            check=check_db,
            solution=DB_SECRET + "\n" + write_file("db.yaml", DB_YAML) + "kubectl apply -f db.yaml\nkubectl rollout status statefulset/db --timeout=180s",
            hints=[
                "Start from the StatefulSet and the headless Service in lesson @n:statefulsets@. Which names, labels and numbers differ?",
                "One variable has a plain `value`, the other a `valueFrom` with a `secretKeyRef`.",
                "A probe can run a command: `exec`, with `command: [\"pg_isready\", \"-U\", \"postgres\"]`. It has the same place as `httpGet`.",
                "If the Pod crashes, read `kubectl logs db-0`. The image explains clearly what it misses.",
            ],
            timeout=180,
        ),
        Task(
            title="Take some orders",
            text=f"""
            The tutor has put `orders.sql` in your directory. It creates a table with {ORDERS}
            orders. Run it in the database (`-i` passes the file on to the command):

            ```
            kubectl exec -i db-0 -- psql -U postgres -d shop < orders.sql
            kubectl exec db-0 -- psql -U postgres -d shop -c 'select count(*) from orders'
            ```

            Then delete the Pod `db-0`, wait for the new one, and count again.
            """,
            check=check_orders,
            solution="kubectl exec -i db-0 -- psql -U postgres -d shop < orders.sql\nkubectl delete pod db-0\nkubectl rollout status statefulset/db --timeout=120s",
            hints=["Run the first command in your own shell, in the `shop` directory: `k8stutor shell`, or press `s`."],
        ),
        Quiz(
            title="Predict: a wrong DELETE",
            text="""
            The database survives the loss of its Pod. Now suppose that someone runs
            `DELETE FROM orders` by mistake. Does the PersistentVolume help you get the
            orders back? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. The disk faithfully stores the mistake. Replicas don't help either: they copy
            it within milliseconds. Only an older copy, kept somewhere else, helps.
            """,
        ),
        Task(
            title="Goal: a nightly backup",
            text=f"""
            Write `backup.yaml` and apply it:

            - A claim `backups` for `1Gi`.
            - A CronJob `db-backup` that runs every night at 02:30, and never starts while
              the previous one is still running.
            - Its Pods use `{DB_IMAGE}`, have the labels `app=shop` and `tier=backup`, and
              have the claim mounted at `/backups`.
            - They run this command. `pg_dump` finds the password in the variable
              `PGPASSWORD`:

            ```
            sh -c 'pg_dump -h db -U postgres shop > /backups/shop-$(date +%F-%H%M%S).sql'
            ```
            """,
            check=check_backup,
            solution=write_file("backup.yaml", BACKUP_YAML) + "kubectl apply -f backup.yaml",
            hints=[
                "Let kubectl write the outline: `kubectl create cronjob db-backup --image=postgres:18-alpine --schedule='30 2 * * *' --dry-run=client -o yaml -- date`",
                "The nesting is `spec.jobTemplate.spec.template.spec`. Labels, volumes and containers all belong to that innermost template.",
                "`kubectl explain cronjob.spec.concurrencyPolicy`",
                "The variable is called `PGPASSWORD`, but the key in the Secret is `POSTGRES_PASSWORD`.",
            ],
        ),
        Task(
            title="Does it work?",
            text="""
            Don't wait until 02:30. Run the backup now, and then look at the result with your
            own eyes.

            To see the files you need a Pod that mounts the claim. Write `backup-shell.yaml`:
            a Pod `backup-shell`, with the same image, labels, `PGPASSWORD` and mount as the
            backup, that just runs `sleep infinity`. You need it again for the restore.

            ```
            kubectl exec backup-shell -- ls -l /backups
            kubectl exec backup-shell -- sh -c 'head -40 /backups/*.sql'
            ```
            """,
            check=check_dump,
            solution=write_file("backup-shell.yaml", SHELL_YAML) + """kubectl apply -f backup-shell.yaml
kubectl create job backup-now --from=cronjob/db-backup
kubectl wait --for=condition=Complete job/backup-now --timeout=120s
kubectl wait --for=condition=Ready pod/backup-shell --timeout=120s""",
            hints=[
                "Lesson @n:jobs@ showed how to run a CronJob right away: `kubectl create job backup-now --from=cronjob/db-backup`.",
                "For the Pod, copy the innermost `spec` of your CronJob and change the command.",
                "If the Job fails, `kubectl logs job/backup-now` shows what `pg_dump` said.",
            ],
        ),
        Task(
            title="Disaster 1: the orders are gone",
            setup=DROP,
            text=f"""
            Someone ran the wrong script against the wrong database:

            ```
            kubectl exec db-0 -- psql -U postgres -d shop -c 'select count(*) from orders'
            ```

            Get the {ORDERS} orders back from your backup. A dump is a file of SQL commands,
            so `psql` can run it.
            """,
            check=check_orders,
            solution=RESTORE,
            hints=[
                "The dump is in `backup-shell`, and that Pod has `psql` and the password too.",
                "`psql -h db -U postgres -d shop -f <file>` runs a file.",
                "`kubectl exec backup-shell -- psql -h db -U postgres -d shop -f /backups/<file>`",
            ],
        ),
        Task(
            title="Disaster 2: everything is gone",
            setup=LOSE_ALL,
            text=f"""
            This time the StatefulSet is gone, and so is its disk. Check with
            `kubectl get statefulset,pods,pvc`.

            Bring back the database with all {ORDERS} orders. You have everything you need:
            your files, and the backup.
            """,
            check=check_rebuilt,
            solution="kubectl apply -f db.yaml\nkubectl rollout status statefulset/db --timeout=180s\n" + RESTORE,
            hints=[
                "Two steps: first an empty database, then the data.",
                "Your `db.yaml` still describes the first one. For the second, do the same as in the previous step.",
            ],
            timeout=180,
        ),
        Quiz(
            title="What if the cluster were gone?",
            text="""
            Imagine that the whole cluster is lost, and all you have is your `shop` directory
            and a copy of the dump. You create a new cluster and apply all your files.

            Which kind of object, that the shop's Pods refer to, is missing?
            """,
            answers=["secret", "secrets", "the secret", "the secrets", "a secret", "db-secret", "api-secret"],
            hints=["Which objects have you created with a command instead of a file, because of what is in them?"],
            explain="""
            The Secrets, `api-secret` and `db-secret`. They need a safe place too: a password
            manager, or encrypted in git with SOPS or Sealed Secrets. The same goes for the
            dumps. Here they are on a disk in the same cluster, which doesn't help you if the
            cluster burns. Real backups go somewhere else, for example to S3 storage.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            You have now practised three different kinds of loss:

            | What is lost | What brings it back |
            |---|---|
            | a Pod | the StatefulSet, on its own |
            | the contents | the backup |
            | the StatefulSet and its disk | your files, and then the backup |

            The plan for a real service is the same three lines, with two numbers added. How
            much can you afford to lose? A nightly backup means up to a day of orders. How
            long may it take to come back? Now you know, because you have done it.

            For databases that can't afford that, tools such as CloudNativePG also ship every
            change to another place as it happens, so you can go back to any minute.
            """,
        ),
        Quiz(
            title="Recall: not a backup",
            text="""
            Three replicas of a database, each with its own disk, and someone deletes a table
            by mistake. What do you need to get it back?
            """,
            answers=["backup", "a backup", "backups", "the backup", "a dump", "dump", "restore"],
            explain="""
            A backup. Replicas protect against losing a machine, not against mistakes.
            """,
        ),
        Quiz(
            title="Recall: try it now",
            text="""
            You have written a CronJob that runs at night. Which kind of object do you create
            from it to test it right away?
            """,
            answers=["job", "a job", "jobs"],
            explain="""
            A Job: `kubectl create job <name> --from=cronjob/<cronjob>`.
            """,
        ),
    ],
)
