from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, fail, require, require_applied, require_deployment_ready
from k8stutor.shop import write_file

METRICS_SERVER = "https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.9.2/components.yaml"

SETUP = f"""
echo "Installing metrics-server..."
kubectl apply -f {METRICS_SERVER} >/dev/null
# kind's kubelets have self-signed certificates.
kubectl patch deployment metrics-server -n kube-system --type=json \\
  -p '[{{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}}]' >/dev/null
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: alpha
spec:
  containers:
    - {{name: app, image: "busybox:1.37", command: [sleep, infinity]}}
---
apiVersion: v1
kind: Pod
metadata:
  name: beta
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sh", "-c", "while :; do :; done"]
      resources:
        limits: {{cpu: 200m}}
---
apiVersion: v1
kind: Pod
metadata:
  name: gamma
spec:
  containers:
    - {{name: app, image: "busybox:1.37", command: [sleep, infinity]}}
EOF
kubectl rollout status deployment/metrics-server -n kube-system --timeout=180s >/dev/null
for i in $(seq 40); do kubectl top pod beta >/dev/null 2>&1 && break; sleep 3; done
"""

# A web server that needs some CPU for every answer.
WEB_YAML = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
        - name: web
          image: busybox:1.37
          command:
            - sh
            - -c
            - |
              mkdir -p /www/cgi-bin
              printf '#!/bin/sh\\necho; i=0; while [ $i -lt 20000 ]; do i=$((i+1)); done; echo done\\n' > /www/cgi-bin/work
              chmod +x /www/cgi-bin/work
              exec httpd -f -p 80 -h /www
          ports:
            - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector:
    app: web
  ports:
    - port: 80
"""

HPA = """
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: web
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: web
  minReplicas: 1
  maxReplicas: 5
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 50
"""

LOAD = "kubectl create deployment load --image=busybox:1.37 --replicas=3 -- sh -c 'while :; do wget -qO- http://web/cgi-bin/work >/dev/null; done'"


def busiest(k):
    r = k.kubectl("top", "pods", "-n", k.ns, "--no-headers", "--sort-by=cpu")
    return [r.stdout.split()[0]] if r.returncode == 0 and r.stdout else ["beta"]


def check_hpa(k):
    require(k, "deployment", "web")
    h = require(k, "hpa", "web", what="HorizontalPodAutoscaler")
    require_applied(h, "hpa.yaml")
    ref = dig(h, "spec.scaleTargetRef", {})
    if ref.get("kind") != "Deployment" or ref.get("name") != "web":
        fail(f"The autoscaler controls {ref.get('kind')} `{ref.get('name')}`; it should control Deployment `web`.")
    if (dig(h, "spec.minReplicas"), dig(h, "spec.maxReplicas")) != (1, 5):
        fail(f"It keeps between {dig(h, 'spec.minReplicas')} and {dig(h, 'spec.maxReplicas')} replicas; it should be between 1 and 5.")
    if not any(dig(m, "resource.name") == "cpu" and dig(m, "resource.target.averageUtilization") == 50 for m in dig(h, "spec.metrics", [])):
        fail("It should aim for an average CPU utilization of 50 percent.")
    return "The autoscaler exists. Whether it works is another matter."


def current_cpu(h: dict) -> int | None:
    return next((v for m in dig(h, "status.currentMetrics", []) or []
                 if (v := dig(m, "resource.current.averageUtilization")) is not None), None)


def check_known(k):
    check_hpa(k)
    d = require(k, "deployment", "web")
    if dig(container(d), "resources.requests.cpu") != "50m":
        fail("The container of `web` should request `50m` of CPU.")
    if dig(d, "status.readyReplicas", 0) < 1:
        fail("No `web` Pod is Ready yet.")
    if current_cpu(require(k, "hpa", "web")) is None:
        fail("The autoscaler still doesn't know how busy `web` is. It takes up to a minute after the new Pod has started.")
    return "Now the autoscaler has a number to work with."


def check_scaled(k):
    h = require(k, "hpa", "web")
    require(k, "deployment", "load")
    n = dig(h, "status.currentReplicas", 0)
    if n < 3:
        fail(f"`web` runs {n} Pods at {current_cpu(h)}% of its request. Wait until there are 3; that can take two minutes.")
    require_deployment_ready(k, "web")
    return f"`web` has grown to {n} Pods, and nobody ran `kubectl scale`."


LESSON = Lesson(
    title="Metrics and autoscaling",
    summary="what is busy, and more Pods when needed",
    namespace="autoscaling",
    setup=SETUP,
    cleanup=f"kubectl delete -f {METRICS_SERVER} --ignore-not-found >/dev/null 2>&1 || true",
    files={"web.yaml": WEB_YAML},
    steps=[
        Page(
            title="How busy is it?",
            text="""
            In lesson @n:resources@ you decided what a Pod may use. What it really uses, you
            haven't been able to see yet. Kubernetes doesn't measure that by itself.

            **metrics-server** is a small add-on that does. It asks each kubelet, every 15
            seconds, how much CPU and memory the containers use, and offers the answer in the
            API. Two things use it:

            ```diagram
             kubelets ──▶ metrics-server ──┬──▶ kubectl top
                                           └──▶ HorizontalPodAutoscaler
                                                  changes the `replicas` of a Deployment
            ```

            It only knows the latest value. For history, graphs and alerts you need a real
            monitoring system, and that is the next lesson.

            The tutor has just installed it.
            """,
        ),
        Quiz(
            title="Find the busy one",
            text="""
            Three Pods are running, and one of them works hard. Which one?

            ```
            kubectl top nodes
            kubectl top pods
            ```
            """,
            answers=busiest,
            hints=["`kubectl top pods --sort-by=cpu`"],
            explain="""
            `beta`, with about `200m`: a fifth of a CPU. That is exactly its limit, so it would
            like more. `kubectl top` can't show you that it is being held back. Remember
            `cpu.stat` from lesson @n:resources@.
            """,
        ),
        Page(
            title="Read an autoscaler",
            text="""
            A **HorizontalPodAutoscaler** (HPA) keeps a Deployment as busy as you want it to
            be, by changing the number of Pods:

            ```
            apiVersion: autoscaling/v2
            kind: HorizontalPodAutoscaler
            metadata:
              name: api
            spec:
              scaleTargetRef:              # whose replicas to change
                apiVersion: apps/v1
                kind: Deployment
                name: api
              minReplicas: 2
              maxReplicas: 10
              metrics:
                - type: Resource
                  resource:
                    name: cpu
                    target:
                      type: Utilization
                      averageUtilization: 70     # percent of what the Pods *request*
            ```

            Every 15 seconds it does one calculation:

            ```
            wanted = current Pods × (measured % / target %), rounded up
            ```

            4 Pods that are at 90% with a target of 60%: 4 × 90 / 60 = 6 Pods.
            """,
        ),
        Quiz(
            title="Do the calculation",
            text="""
            A Deployment has 3 Pods. They use 120% of their CPU request on average, and the
            target is 60%. How many Pods does the autoscaler want?
            """,
            answers=["6", "six"],
            hints=["3 × 120 / 60"],
            explain="""
            Six: twice as busy as you want, so twice as many Pods. More than 100% is possible,
            because it is a share of the request, and a Pod may use more than it requests.
            """,
        ),
        Task(
            title="Write an autoscaler",
            text="""
            `web.yaml` is a small web server that has to calculate for every answer. Apply it.
            Then write `hpa.yaml`: an autoscaler `web` that keeps the Deployment `web` at about
            50% CPU, with 1 to 5 Pods. Apply that too.
            """,
            check=check_hpa,
            solution="kubectl apply -f web.yaml\n" + write_file("hpa.yaml", HPA) + "kubectl apply -f hpa.yaml",
            hints=["The example on the page before the last question needs only a few changes."],
        ),
        Quiz(
            title="Unknown",
            text="""
            Give it half a minute, and look at the TARGETS column:

            ```
            kubectl get hpa web
            kubectl describe hpa web
            ```

            It says `<unknown>`, and an event says why. The autoscaler wants a percentage of
            something that the container in `web.yaml` doesn't have. What is missing: a CPU
            `request` or a CPU `limit`?
            """,
            answers=["request", "requests", "a request", "cpu request", "a cpu request"],
            hints=["The event begins with `failed to get cpu utilization: missing ...`."],
            explain="""
            The request. "50% of nothing" can't be calculated. This is the most common reason
            why an autoscaler does nothing.
            """,
        ),
        Task(
            title="Give it a number",
            text="""
            Change `web.yaml` so that the container requests `50m` of CPU, and apply it. Wait
            until TARGETS shows a percentage.
            """,
            check=check_known,
            solution="sed -i 's|^          image: busybox:1.37|&\\n          resources:\\n            requests:\\n              cpu: 50m|' web.yaml\nkubectl apply -f web.yaml\nkubectl rollout status deployment/web --timeout=60s",
            hints=[
                "`resources` goes next to `image`, as in lesson @n:resources@.",
                "`kubectl get hpa web -w`. It can take a minute.",
            ],
            timeout=180,
        ),
        Task(
            title="Turn up the load",
            text=f"""
            Start three clients that ask for a page over and over, and watch the autoscaler:

            ```
            {LOAD}
            kubectl get hpa web -w
            ```

            The step is done when `web` has at least 3 Pods.
            """,
            check=check_scaled,
            solution=LOAD,
            hints=["Copy the command as it is. Then wait: first the measurement has to go up, then the number of Pods."],
            timeout=300,
        ),
        Quiz(
            title="Predict: the load goes away",
            text="""
            If you delete the clients now (`kubectl delete deployment load`), does `web` go back
            to 1 Pod within 30 seconds? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. On the way up it acts at once, but on the way down it waits five minutes to see
            whether the load really stays away. Otherwise the number of Pods would go up and
            down all the time. `spec.behavior` changes that.
            """,
        ),
        Page(
            title="When not to, and what else there is",
            text="""
            - **The number of replicas has one owner.** With an autoscaler, leave `replicas`
              out of your manifest. Otherwise every `kubectl apply`, or every GitOps sync,
              sets it back.
            - **It only helps if more Pods help.** If the database is slow, more web Pods make
              it worse.
            - **New Pods need room.** If no node has any left, they stay `Pending`. In a cloud,
              the *Cluster Autoscaler* or *Karpenter* adds nodes. On your own hardware,
              nothing happens.
            - The *Vertical Pod Autoscaler* is an add-on that works out good requests instead
              of changing the number of Pods. Even if you only read its advice, it is useful.

            For your own small services you will seldom need an autoscaler. But you will use
            `kubectl top` every week, for one thing above all: comparing what Pods request
            with what they really use.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            ```diagram
             kubelet ──▶ metrics-server ──▶ HPA web ──refers to──▶ Deployment web
                                                    changes `replicas`   │ owns
                                                                         ▼
                                                                     ReplicaSet ──▶ Pods
            ```

            The HPA never touches a Pod. It changes one number in one record, and the
            controllers you already know do the rest.
            """,
        ),
        Quiz(
            title="Recall: percent of what",
            text="""
            An autoscaler aims for 50% CPU utilization. Is that 50% of the Pod's request or of
            its limit?
            """,
            answers=["request", "the request", "requests", "its request"],
            explain="""
            Of the request. Without one, TARGETS shows `<unknown>` and nothing is scaled.
            """,
        ),
        Quiz(
            title="Recall: no numbers",
            text="""
            On a new cluster, `kubectl top pods` says `Metrics API not available`. Which add-on
            is missing?
            """,
            answers=["metrics-server", "metrics server", "the metrics-server"],
            explain="""
            metrics-server. Many distributions, such as k3s, bring it along; kubeadm and kind
            don't.
            """,
        ),
    ],
)
