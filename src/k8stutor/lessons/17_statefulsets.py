from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, pod_ready, pod_state, pods_for, require, require_applied,
)
from k8stutor.shop import write_file


def sts_yaml(name: str, replicas: int) -> str:
    return f"""
apiVersion: v1
kind: Service
metadata:
  name: {name}
spec:
  clusterIP: None
  selector:
    app: {name}
  ports:
    - port: 80
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: {name}
spec:
  serviceName: {name}
  replicas: {replicas}
  selector:
    matchLabels:
      app: {name}
  template:
    metadata:
      labels:
        app: {name}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports:
            - containerPort: 80
          volumeMounts:
            - name: data
              mountPath: /usr/share/nginx/html
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: [ReadWriteOnce]
        resources:
          requests:
            storage: 100Mi
"""


DEMO = f"""
kubectl apply -f - >/dev/null <<'EOF'
{sts_yaml("demo", 2)}
---
apiVersion: v1
kind: Pod
metadata:
  name: client
spec:
  containers:
    - {{name: sh, image: "busybox:1.37", command: [sleep, infinity]}}
EOF
kubectl rollout status statefulset/demo --timeout=180s >/dev/null
for i in 0 1; do kubectl exec demo-$i -- sh -c "echo page of demo-$i > /usr/share/nginx/html/index.html"; done
kubectl wait --for=condition=Ready pod/client --timeout=120s >/dev/null
"""

BROKEN = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: broken
spec:
  serviceName: broken
  replicas: 3
  selector:
    matchLabels: {app: broken}
  template:
    metadata:
      labels: {app: broken}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          readinessProbe:
            httpGet: {path: /not-there, port: 80}
            periodSeconds: 3
EOF
kubectl wait --for=jsonpath='{.status.phase}'=Running pod/broken-0 --timeout=120s >/dev/null
"""


def require_sts(k, name: str, replicas: int) -> dict:
    s = require(k, "statefulset", name, what="StatefulSet")
    want = dig(s, "spec.replicas", 1)
    if want != replicas:
        fail(f"StatefulSet `{name}` asks for {want} replicas; it should ask for {replicas}.")
    ready = dig(s, "status.readyReplicas", 0)
    if ready < replicas:
        bad = [p for p in pods_for(k, dig(s, "spec.selector.matchLabels", {})) if not pod_ready(p)]
        fail(f"StatefulSet `{name}` has {ready}/{replicas} Pods ready." + (" " + pod_state(bad[0]) if bad else ""))
    return s


def check_store(k):
    s = require_sts(k, "store", 3)
    require_applied(s, "store.yaml")
    if labels(s["spec"]["template"]).get("app") != "store":
        fail("The Pods of `store` should have the label `app=store`.")
    claims = dig(s, "spec.volumeClaimTemplates", [])
    if not claims:
        fail("StatefulSet `store` has no `volumeClaimTemplates`, so its Pods have no storage of their own. "
             "That field can't be added later: delete the StatefulSet and apply again.")
    if "/usr/share/nginx/html" not in [m["mountPath"] for m in container(s).get("volumeMounts", [])]:
        fail("The container doesn't mount the storage at `/usr/share/nginx/html`.")
    svc = require(k, "service", "store")
    if dig(svc, "spec.clusterIP") != "None":
        fail("Service `store` has an IP of its own. A headless Service has `clusterIP: None`; delete the Service and apply again to change it.")
    if dig(s, "spec.serviceName") != "store":
        fail(f"The StatefulSet names the Service `{dig(s, 'spec.serviceName')}` in `serviceName`; it should be `store`.")
    rc, out = k.exec("client", "nslookup", "store-1.store.statefulsets.svc.cluster.local")
    if rc != 0:
        fail(f"`store-1.store` has no address in DNS: {out[-150:]}")
    return "Three Pods with names of their own, a disk each, and an address each."


def check_kept(k):
    require_sts(k, "store", 3)
    pod = require(k, "pod", "store-2")
    marker = k.get("configmap", "store-original")
    if marker and dig(marker, "data.uid") == pod["metadata"]["uid"]:
        fail("`store-2` is still the original Pod. Scale down to 1, wait until the Pod is gone, and scale up again.")
    rc, out = k.exec("store-2", "cat", "/usr/share/nginx/html/keep.txt")
    if rc != 0:
        fail("The new `store-2` has no file `keep.txt` in `/usr/share/nginx/html`. Create it before you scale down.")
    return "`store-2` is a new Pod, and it got its old disk back."


LESSON = Lesson(
    title="StatefulSets",
    summary="Pods with a name and a disk of their own",
    namespace="statefulsets",
    steps=[
        Page(
            title="When Pods are not interchangeable",
            text="""
            A Deployment treats its Pods as copies: any one can be replaced by any other, and
            they all have random names. That suits a web server, but not a database. Its
            replicas hold different data and have different roles, and they must find each
            other by name.

            A **StatefulSet** gives every Pod an identity that survives the Pod:

            ```diagram
             Deployment web                  StatefulSet db
               web-7c5-x7k2q                   db-0 ──▶ its own disk data-db-0
               web-7c5-p9d4m                   db-1 ──▶ its own disk data-db-1
               random names, no disks          fixed names, one disk each
               or one they all share

             replace a Pod:                  replace a Pod:
               a new name, a clean start       the same name, the same disk
            ```

            It also takes things in order: `db-0` must be Ready before `db-1` is created, and
            on the way down the highest number goes first.
            """,
        ),
        Quiz(
            title="See one work",
            setup=DEMO,
            text="""
            The tutor has created a StatefulSet `demo` with 2 Pods, each with its own disk
            and its own page. Look at them, and note the IPs:

            ```
            kubectl get pods -l app=demo -o wide
            kubectl get pvc
            ```

            Delete one, wait a few seconds, and look again:

            ```
            kubectl delete pod demo-1
            kubectl get pods -l app=demo -o wide
            kubectl exec demo-1 -- cat /usr/share/nginx/html/index.html
            ```

            What is the name of the Pod that replaced `demo-1`?
            """,
            answers=["demo-1", "pod demo-1"],
            hints=["Compare the names before and after."],
            explain="""
            `demo-1` again, and it found the page that the old Pod had. Its IP did change,
            so other programs should use its name, not its IP.
            """,
        ),
        Page(
            title="Read the manifest",
            text="""
            Most of `demo` looks like a Deployment. The differences are marked:

            ```
            apiVersion: apps/v1
            kind: StatefulSet
            metadata:
              name: demo
            spec:
              serviceName: demo              # 1. the Service that gives Pods a name in DNS
              replicas: 2
              selector:
                matchLabels:
                  app: demo
              template:
                metadata:
                  labels:
                    app: demo
                spec:
                  containers:
                    - name: nginx
                      image: nginx:1.27-alpine
                      volumeMounts:
                        - name: data
                          mountPath: /usr/share/nginx/html
              volumeClaimTemplates:          # 2. one claim per Pod, instead of `volumes`
                - metadata:
                    name: data
                  spec:                      # the same `spec` as in a PVC
                    accessModes: [ReadWriteOnce]
                    resources:
                      requests:
                        storage: 100Mi
            ```

            The Service is special too. It has `clusterIP: None`, which makes it
            **headless**: it has no IP of its own, and only puts the Pods' addresses in DNS.

            ```
            apiVersion: v1
            kind: Service
            metadata:
              name: demo
            spec:
              clusterIP: None
              selector:
                app: demo
              ports:
                - port: 80
            ```
            """,
        ),
        Quiz(
            title="A name for each Pod",
            text="""
            Ask DNS from the `client` Pod, first for the Service and then for one Pod:

            ```
            kubectl exec client -- nslookup demo.statefulsets.svc.cluster.local
            kubectl exec client -- nslookup demo-0.demo.statefulsets.svc.cluster.local
            kubectl exec client -- wget -qO- http://demo-0.demo
            ```

            How many addresses does the first name have?
            """,
            answers=["2", "two"],
            hints=["Count the `Address:` lines below `Name:`. The one at the top is the DNS server itself."],
            explain="""
            Two: one for each Pod. A normal Service would have given its own, single IP. A
            database client uses names like `demo-0.demo` to reach exactly the Pod it wants,
            for example the one that accepts writes.
            """,
        ),
        Task(
            title="Write a StatefulSet",
            text="""
            Write `store.yaml` from an empty file, and apply it:

            - 3 Pods of `nginx:1.27-alpine`, named `store-0` to `store-2`, labelled
              `app=store`.
            - Each has its own `100Mi` of storage, where nginx keeps its pages.
            - Each can be reached by name, such as `store-1.store`.

            Watch them start one after the other: `kubectl get pods -w`.
            """,
            check=check_store,
            solution=write_file("store.yaml", sts_yaml("store", 3)) + "kubectl apply -f store.yaml\nkubectl rollout status statefulset/store --timeout=180s",
            hints=[
                "You need two objects: a headless Service and a StatefulSet.",
                "nginx keeps its pages in `/usr/share/nginx/html`.",
                "Most fields of a StatefulSet can't be changed later. After a mistake: `kubectl delete statefulset store`, and apply again.",
            ],
            timeout=180,
        ),
        Quiz(
            title="Predict: scaling down",
            text="""
            Next you scale `store` from 3 Pods to 1. How many PersistentVolumeClaims of
            `store` will be left?
            """,
            answers=["3", "three"],
            explain="""
            Three. A StatefulSet doesn't delete claims, because deleting a claim deletes the
            data. That is safe, but the disks also keep costing money until you delete them
            yourself.
            """,
        ),
        Task(
            title="Down and up again",
            setup="""
uid=$(kubectl get pod store-2 -o jsonpath='{.metadata.uid}' 2>/dev/null || true)
kubectl create configmap store-original --from-literal=uid="$uid" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
""",
            text="""
            Prove it. Create a file `keep.txt` among the pages of `store-2`, scale the
            StatefulSet to 1, and then back to 3. The file should still be there.

            Look at `kubectl get pods,pvc` in between.
            """,
            check=check_kept,
            solution="""
kubectl exec store-2 -- sh -c 'echo still here > /usr/share/nginx/html/keep.txt'
kubectl scale statefulset store --replicas=1
kubectl wait --for=delete pod/store-2 --timeout=60s
kubectl scale statefulset store --replicas=3
kubectl rollout status statefulset/store --timeout=120s
""",
            hints=[
                "`kubectl exec store-2 -- touch /usr/share/nginx/html/keep.txt`",
                "`kubectl scale statefulset store --replicas=1`",
            ],
        ),
        Quiz(
            title="One that gets stuck",
            setup=BROKEN,
            text="""
            A new StatefulSet, `broken`, should have 3 Pods. Look at how far it has come, and
            find out why it stops there.

            ```
            kubectl get statefulset broken
            kubectl get pods -l app=broken
            ```

            Which one of its Pods holds up the others?
            """,
            answers=["broken-0"],
            hints=["`kubectl describe pod` on the one that exists. Is it Ready?"],
            explain="""
            `broken-0`: its readiness probe asks for a page that doesn't exist, so it never
            becomes Ready, and `broken-1` is never created. A Deployment would have started
            all three at once. When a StatefulSet has too few Pods, look at the lowest one
            that isn't Ready.
            """,
        ),
        Page(
            title="Should you run a database like this?",
            text="""
            A StatefulSet gives a database stable names and disks. It knows nothing about
            databases:

            - It doesn't set up replication. Three Pods of PostgreSQL are three separate,
              empty databases until something configures them.
            - It doesn't pick a new primary when one fails.
            - It doesn't make backups.

            So there are three reasonable choices:

            | | Good for |
            |---|---|
            | One replica and good backups | your own services, small internal apps |
            | An **operator** (lesson @n:operators@), such as CloudNativePG | a database that must survive the loss of a node |
            | A database outside the cluster | when you already have one that is run well |

            In the next lesson you do the first, including the part that people skip:
            restoring the backup.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            ```diagram
             StatefulSet store ━━owns━━▶ Pod store-0 ──▶ PVC data-store-0 ──▶ PV
                    │                    Pod store-1 ──▶ PVC data-store-1 ──▶ PV
                    │                    Pod store-2 ──▶ PVC data-store-2 ──▶ PV
                    └──refers to──▶ Service store (headless) ┄┄selects┄┄▶ the Pods
            ```

            There is no ReplicaSet in between. The StatefulSet creates its Pods itself,
            because it has to know which one is which. The claims are created from the
            template but not owned by the StatefulSet, and that is why your data survived.
            """,
        ),
        Quiz(
            title="Recall: one disk each",
            text="""
            Which field of a StatefulSet makes sure that every Pod gets a
            PersistentVolumeClaim of its own?
            """,
            answers=["volumeClaimTemplates", "spec.volumeClaimTemplates", "volumeClaimTemplate"],
            explain="""
            `volumeClaimTemplates`. With an ordinary `volumes` entry that names a claim, all
            Pods would share the same one.
            """,
        ),
        Quiz(
            title="Recall: Deployment or StatefulSet",
            text="""
            You are going to run three copies of a web app that keeps all its data in a
            database elsewhere. Deployment or StatefulSet?
            """,
            answers=["deployment", "a deployment"],
            explain="""
            A Deployment. The copies have nothing of their own to remember, so they are
            interchangeable. A StatefulSet would only make updates slower.
            """,
        ),
    ],
)
