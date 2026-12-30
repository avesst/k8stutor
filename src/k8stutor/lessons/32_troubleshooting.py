from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, require, require_deployment_ready

NS = "troubleshoot"


def fetch(k, url):
    rc, out = k.exec("toolbox", "wget", "-qO-", "-T", "3", url, timeout=20)
    return rc, out


def endpoints_ready(k, svc):
    n = 0
    for es in k.list("endpointslices", selector=f"kubernetes.io/service-name={svc}"):
        n += sum(1 for e in es.get("endpoints") or [] if dig(e, "conditions.ready", True))
    return n


def check_api_image(k):
    d = require_deployment_ready(k, "api")
    return f"Deployment `api` runs `{d['spec']['template']['spec']['containers'][0]['image']}`, and all replicas are ready."


def check_web_config(k):
    require_deployment_ready(k, "web")
    return "Deployment `web` is up: its config volume mounts now."


def check_web_service(k):
    require(k, "service", "web")
    if endpoints_ready(k, "web") == 0:
        fail("Service `web` still has no ready endpoints. Compare its selector with the labels on the Pods it should find.")
    rc, out = fetch(k, "http://web")
    if rc != 0 or "Welcome to the shop" not in out:
        fail(f"Service `web` has endpoints, but `wget http://web` from `toolbox` gives: {out[-150:]}")
    return "Service `web` finds its Pods and serves the shop page."


def check_api_service(k):
    require(k, "service", "api")
    if endpoints_ready(k, "api") == 0:
        fail("Service `api` has no ready endpoints. Is Deployment `api` running?")
    rc, out = fetch(k, "http://api")
    if rc != 0:
        fail(f"Service `api` has endpoints, but connections fail: {out[-150:]}")
    return "Service `api` answers."


SETUP = f"""
kubectl apply -n {NS} -f - <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: web-content
data:
  index.html: |
    <h1>Welcome to the shop</h1>
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 2
  selector:
    matchLabels: {{app: shop, tier: web}}
  template:
    metadata:
      labels: {{app: shop, tier: web}}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports: [{{containerPort: 80}}]
          volumeMounts:
            - name: content
              mountPath: /usr/share/nginx/html
      volumes:
        - name: content
          configMap:
            name: web-content
            items:
              - key: index.htm
                path: index.html
---
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector: {{app: shop, tier: frontend}}
  ports: [{{port: 80, targetPort: 80}}]
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 2
  selector:
    matchLabels: {{app: shop, tier: api}}
  template:
    metadata:
      labels: {{app: shop, tier: api}}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpnie
          ports: [{{containerPort: 80}}]
---
apiVersion: v1
kind: Service
metadata:
  name: api
spec:
  selector: {{app: shop, tier: api}}
  ports: [{{port: 80, targetPort: 8080}}]
---
apiVersion: v1
kind: Pod
metadata:
  name: toolbox
spec:
  containers:
    - {{name: sh, image: "busybox:1.37", command: [sleep, infinity]}}
EOF
kubectl wait -n {NS} --for=condition=Ready pod/toolbox --timeout=120s
"""

METHOD = """
            ```
            kubectl get all                      # what exists, what is not Ready?
            kubectl describe <kind> <name>       # spec + Events at the bottom
            kubectl get events --sort-by=.lastTimestamp
            kubectl logs <pod> [--previous]      # what did the program say?
            kubectl get endpointslices           # does a Service find its Pods?
            kubectl exec toolbox -- wget -qO- -T 3 http://<service>
            ```
"""

LESSON = Lesson(
    title="Troubleshooting challenge",
    summary="find and fix four faults in a broken app",
    namespace=NS,
    setup=SETUP,
    steps=[
        Page(
            title="Something is wrong with the shop",
            text=f"""
            The tutor has deployed a small app in this namespace. A colleague says
            "it's all deployed, but nothing works". The app consists of:

            - `web`: an nginx Deployment that serves a page from the ConfigMap
              `web-content`, behind the Service `web`.
            - `api`: an nginx Deployment behind the Service `api`.
            - `toolbox`: a busybox Pod for testing from inside the cluster.

            ```diagram
            toolbox ──wget──▶ Service web ──▶ web Pods (nginx)
                                                 │ mounts
                                                 ▼
                                            ConfigMap web-content

            toolbox ──wget──▶ Service api ──▶ api Pods (nginx)
            ```

            There are **four faults**. Each of the next steps names a
            symptom; find the cause and fix it. Fix things the GitOps-friendly way if
            you like (`kubectl get ... -o yaml > file`, edit, `kubectl apply -f`), or
            quickly with `kubectl edit`, `kubectl set image` and similar.

            The method matters more than the answer. Work from the outside in:
            {METHOD}
            The hints (press h) point you to the right tool, not to the answer. Use the
            solution (press x) only as a last resort.
            """,
        ),
        Task(
            title="Fault 1: the api Pods never start",
            text="""
            `kubectl get pods` shows the `api` Pods are not running.

            Find out what state they are in, why, and fix the Deployment. (Lessons @n:pods@
            and @n:deployments@.)
            """,
            check=check_api_image,
            timeout=150,
            solution="kubectl set image deployment/api nginx=nginx:1.27-alpine\nkubectl rollout status deployment/api --timeout=120s",
            hints=[
                "Read the STATUS column, then `kubectl describe pod <one api pod>` and look at the Events.",
                "The events say the kubelet cannot pull something. Compare the image name letter by letter with the one `web` uses.",
                "`kubectl set image deployment/api <container>=<image>` changes the image and starts a rollout.",
            ],
        ),
        Task(
            title="Fault 2: the web Pods hang in ContainerCreating",
            text="""
            The `web` Pods are stuck before their containers even start. No container
            has run, so there are no logs to read.

            Find out what the kubelet is waiting for, and fix the Deployment.
            (Lesson @n:config@.)
            """,
            check=check_web_config,
            timeout=150,
            solution="""kubectl patch deployment web --type=json -p '[{"op":"replace","path":"/spec/template/spec/volumes/0/configMap/items/0/key","value":"index.html"}]'
kubectl rollout status deployment/web --timeout=120s""",
            hints=[
                "`kubectl describe pod <one web pod>`. The Events at the bottom show a `FailedMount` warning.",
                "Compare the keys in `kubectl get configmap web-content -o yaml` with the `items` in the Deployment's volume.",
                "Fix the Deployment (`kubectl edit deployment web`), not the ConfigMap: the ConfigMap is right.",
            ],
        ),
        Task(
            title="Fault 3: the web Service goes nowhere",
            text="""
            The web Pods are running now, but:

            ```
            kubectl exec toolbox -- wget -qO- -T 3 http://web
            ```

            fails. Find out why the Service does not reach the Pods, and fix it.
            (Lessons @n:labels@ and @n:services@.)
            """,
            check=check_web_service,
            solution="""kubectl patch service web --type=merge -p '{"spec":{"selector":{"app":"shop","tier":"web"}}}'""",
            hints=[
                "`kubectl get endpointslices`: how many endpoints does `web` have?",
                "A Service finds Pods by labels. Compare `kubectl describe service web` (Selector) with `kubectl get pods --show-labels`.",
            ],
        ),
        Task(
            title="Fault 4: the api Service refuses connections",
            text="""
            The api Pods are running, and the Service even has endpoints:

            ```
            kubectl get endpointslices -l kubernetes.io/service-name=api
            kubectl exec toolbox -- wget -qO- -T 3 http://api
            ```

            but the connection fails anyway. Find out why. (Lesson @n:services@.)
            """,
            check=check_api_service,
            solution="""kubectl patch service api --type=json -p '[{"op":"replace","path":"/spec/ports/0/targetPort","value":80}]'""",
            hints=[
                "Look at the PORTS column of the endpoint slice, and at the port the container actually listens on.",
                "`kubectl describe service api`: compare `TargetPort` with the `containerPort` in the Deployment.",
            ],
        ),
        Page(
            title="A troubleshooting checklist",
            text="""
            You have just seen the most common failures in practice. Next time, walk
            the chain from the user towards the process:

            1. **Does it exist?** `kubectl get all`, and look for Pods that are not
               `Running` or `READY` counts below the target.
            2. **Pod not running?** `kubectl describe pod`, then read the Events:
               - `ImagePullBackOff`: wrong image name or tag, a private registry
                 without pull credentials, or no network.
               - `Pending`: no node fits (resources, taints, node selector:
                 lessons @n:resources@ and @n:scheduling@) or a PVC is unbound (lesson @n:storage@).
               - `ContainerCreating` for long: volume or ConfigMap/Secret problems.
               - `CrashLoopBackOff`: the program starts and dies, so read
                 `kubectl logs --previous`.
               - `Running` but not Ready: the readiness probe fails (lesson @n:probes@).
            3. **Service unreachable?** `kubectl get endpointslices`. No endpoints
               means the selector and labels do not match. Endpoints but connection
               refused means a wrong `targetPort`, or that no Pod is Ready: unready
               Pods are listed too, so check the READY column of `kubectl get pods`.
            4. **Still unclear?** Test from inside with a toolbox Pod, or attach a
               debug container: `kubectl debug -it <pod> --image=busybox:1.37
               --target=<container>`.

            And if none of that fits, the cause may be one of these:

            - No Pods at all: look at the events of the ReplicaSet. A Pod Security rule or a
              quota may have refused them (lesson @n:podsecurity@).
            - A connection that times out instead of being refused: a NetworkPolicy (lesson
              @n:netpol@).
            - Your change disappears again, or never arrives: GitOps (lesson @n:gitops@).
            - `Pending` without any event, or a node that is `NotReady`: the cluster itself
              (lesson @n:nodes@).

            ```diagram
             get all ──▶ describe ──▶ events ──▶ logs ──▶ endpoints
             what       spec and     what the   what the  does the
             exists?    conditions   cluster    program   Service
                                     did        said      find Pods?
            ```

            Fix the source (the manifest in git), not only the live object. Otherwise
            the next deploy, or a GitOps sync, brings the bug back.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            Each fault you fixed was one broken link on the concept map:

            | Fault | Link | Where it showed |
            |---|---|---|
            | api Pods never start | Pod **refers to** an image by name | `ImagePullBackOff`, events |
            | web Pods in ContainerCreating | Pod **refers to** a ConfigMap key | events on the Pod |
            | web Service goes nowhere | Service **selects** Pods | empty EndpointSlice |
            | api Service refuses | Service **refers to** a port | `targetPort` vs `containerPort` |

            The method is always the same: start from the symptom, follow the links
            backwards, and at each object compare what the record wants with what its
            `status` and events say.
            """,
        ),
        Quiz(
            title="Recall: an empty Service",
            text="""
            The web Service had no endpoints. Which kind of link was broken: owns,
            selects or refers to?
            """,
            answers=["selects", "select", "selector", "selection", "labels", "label selector"],
            explain="""
            Selects: the selector matched no Pods.
            """,
        ),
        Quiz(
            title="Recall: stuck creating",
            text="""
            The web Pods hung in `ContainerCreating` because their volume named a
            ConfigMap key that does not exist. Which kind of link was broken?
            """,
            answers=["refers to", "refers", "refer", "refers to (name)", "reference", "by name"],
            explain="""
            Refers to: the Pod names something that does not exist, and the kubelet
            waits for it.
            """,
        ),
    ],
)
