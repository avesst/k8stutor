import json
from urllib.parse import quote

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, fail, labels, require, require_applied, require_deployment_ready
from k8stutor.shop import write_file

APP_IMAGE = "ghcr.io/stefanprodan/podinfo:6.9.2"

SETUP = f"""
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: ServiceAccount
metadata: {{name: prometheus}}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {{name: prometheus}}
rules:
  - {{apiGroups: [""], resources: [pods], verbs: [get, list, watch]}}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {{name: prometheus}}
roleRef: {{apiGroup: rbac.authorization.k8s.io, kind: Role, name: prometheus}}
subjects: [{{kind: ServiceAccount, name: prometheus}}]
---
apiVersion: v1
kind: ConfigMap
metadata: {{name: prometheus-config}}
data:
  prometheus.yml: |
    global:
      scrape_interval: 5s
      evaluation_interval: 5s
    rule_files: [/etc/prometheus/rules/*.yaml]
    scrape_configs:
      - job_name: pods
        kubernetes_sd_configs:
          - role: pod
            namespaces: {{own_namespace: true}}
        relabel_configs:
          # Only Pods that ask for it, on the port that they name.
          - source_labels: [__meta_kubernetes_pod_annotation_prometheus_io_scrape]
            regex: "true"
            action: keep
          - source_labels: [__meta_kubernetes_pod_ip, __meta_kubernetes_pod_annotation_prometheus_io_port]
            regex: (.+);(.+)
            replacement: $1:$2
            target_label: __address__
          - {{source_labels: [__meta_kubernetes_pod_label_app], target_label: app}}
          - {{source_labels: [__meta_kubernetes_pod_name], target_label: pod}}
          # A Pod with several containers or ports is still one target.
          - {{action: labeldrop, regex: __meta_.*}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {{name: prometheus}}
spec:
  selector:
    matchLabels: {{app: prometheus}}
  template:
    metadata:
      labels: {{app: prometheus}}
      annotations: {{prometheus.io/scrape: "true", prometheus.io/port: "9090"}}
    spec:
      serviceAccountName: prometheus
      containers:
        - name: prometheus
          image: prom/prometheus:v3.17.0
          args: [--config.file=/etc/prometheus/prometheus.yml]
          readinessProbe:
            httpGet: {{path: /-/ready, port: 9090}}
          volumeMounts:
            - {{name: config, mountPath: /etc/prometheus/prometheus.yml, subPath: prometheus.yml}}
            - {{name: rules, mountPath: /etc/prometheus/rules}}
      volumes:
        - name: config
          configMap: {{name: prometheus-config}}
        - name: rules
          configMap: {{name: alert-rules, optional: true}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {{name: legacy}}
spec:
  selector:
    matchLabels: {{app: legacy}}
  template:
    metadata:
      labels: {{app: legacy}}
      annotations: {{prometheus.io/scrape: "true", prometheus.io/port: "9999"}}
    spec:
      containers:
        - {{name: nginx, image: "nginx:1.27-alpine"}}
EOF
kubectl rollout status deployment/prometheus --timeout=180s >/dev/null
kubectl rollout status deployment/legacy --timeout=120s >/dev/null
sleep 8
"""

API_YAML = f"""
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: api
  template:
    metadata:
      labels:
        app: api
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "9898"
    spec:
      containers:
        - name: podinfo
          image: {APP_IMAGE}
          ports:
            - containerPort: 9898
---
apiVersion: v1
kind: Service
metadata:
  name: api
spec:
  selector:
    app: api
  ports:
    - port: 80
      targetPort: 9898
"""

# About one in five requests fails.
CUSTOMERS = """
kubectl get service api >/dev/null 2>&1 || { echo "Service api does not exist yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata: {name: customers}
spec:
  selector:
    matchLabels: {app: customers}
  template:
    metadata:
      labels: {app: customers}
    spec:
      containers:
        - name: sh
          image: busybox:1.37
          command:
            - sh
            - -c
            - |
              while :; do
                for path in / / / / status/503; do wget -qO- -T 2 http://api/$path >/dev/null 2>&1; sleep 0.2; done
              done
EOF
kubectl rollout status deployment/customers --timeout=60s >/dev/null
sleep 15
"""

QUERY = "kubectl exec deploy/prometheus -- promtool query instant http://localhost:9090"

RULES = """
apiVersion: v1
kind: ConfigMap
metadata:
  name: alert-rules
data:
  shop.yaml: |
    groups:
      - name: shop
        rules:
          - alert: ApiErrors
            expr: |
              sum(rate(http_requests_total{app="api", status=~"5.."}[1m]))
                / sum(rate(http_requests_total{app="api"}[1m])) > 0.05
            for: 30s
            labels:
              severity: critical
            annotations:
              summary: More than 5% of the requests to the api fail.
"""


def prom(k, path: str) -> dict:
    rc, out = k.exec("deploy/prometheus", "wget", "-qO-", "-T", "5", f"http://localhost:9090/api/v1/{path}")
    if rc != 0:
        fail(f"Prometheus doesn't answer: {out[-150:]}. See `kubectl get pods -l app=prometheus`.")
    return json.loads(out)["data"]


def query(k, expr: str) -> list[dict]:
    return prom(k, f"query?query={quote(expr)}")["result"]


def check_api(k):
    d = require(k, "deployment", "api")
    require_applied(d, "api.yaml")
    if not container(d)["image"].startswith("ghcr.io/stefanprodan/podinfo"):
        fail(f"Deployment `api` runs `{container(d)['image']}`; it should run `{APP_IMAGE}`.")
    if labels(d["spec"]["template"]).get("app") != "api":
        fail("The Pods should have the label `app=api`.")
    require_deployment_ready(k, "api", replicas=2)
    svc = require(k, "service", "api")
    if dig(svc, "spec.ports.0.port") != 80:
        fail("Clients should reach the Service `api` on port 80.")
    if dig(d, "metadata.annotations", {}).get("prometheus.io/scrape") and not dig(d, "spec.template.metadata.annotations"):
        fail("The annotations are on the Deployment. Prometheus looks at Pods, so they belong in the Pod template.")
    rc, out = k.exec("deploy/prometheus", "wget", "-qO-", "-T", "3", "http://api/version")
    if rc != 0:
        fail(f"`http://api` doesn't answer: {out[-150:]}. Do the Service's selector and `targetPort` fit the Pods?")
    up = [r["value"][1] for r in query(k, 'up{app="api"}')]
    if len(up) < 2:
        fail(f"Prometheus has found {len(up)} `api` Pods so far; there should be 2. New Pods appear after a few seconds.")
    if "0" in up:
        fail("Prometheus has found the Pods, but can't read their numbers. Is the port in the annotation right?")
    return "Prometheus found both Pods by itself."


def check_alert(k):
    cm = require(k, "configmap", "alert-rules")
    require_applied(cm, "rules.yaml")
    rules = [r for g in prom(k, "rules")["groups"] for r in g["rules"] if r.get("type") == "alerting"]
    if not rules:
        _, log = k.exec("deploy/prometheus", "sh", "-c", "promtool check rules /etc/prometheus/rules/*.yaml 2>&1 | tail -5")
        fail(f"Prometheus knows no alerts yet. Has it been restarted since you created the ConfigMap? `promtool` says: {log[-300:]}")
    rule = next((r for r in rules if r["name"] == "ApiErrors"), None)
    if not rule:
        fail(f"There is no alert `ApiErrors`; Prometheus knows {[r['name'] for r in rules]}.")
    if rule.get("duration") != 30:
        fail(f"The alert goes off after {rule.get('duration')} seconds; it should wait 30.")
    if rule["state"] != "firing":
        fail(f"The alert is `{rule['state']}`. It goes from `inactive` to `pending`, and after 30 seconds to `firing`. "
             "If it stays `inactive`, try its expression as a query.")
    return "The alert is firing. In real life, somebody's phone is ringing now."


def check_quiet(k):
    rules = [r for g in prom(k, "rules")["groups"] for r in g["rules"] if r["name"] == "ApiErrors"]
    if not rules:
        fail("The alert `ApiErrors` is gone. The customers should be happy, not the alarm removed.")
    if not query(k, 'sum(rate(http_requests_total{app="api"}[1m])) > 0'):
        fail("Nobody asks the api for anything any more. The customers should still be there.")
    if rules[0]["state"] != "inactive":
        fail(f"The alert is still `{rules[0]['state']}`. The query looks one minute back, so it takes a while after the repair.")
    return "No more errors, and the alert went away by itself."


LESSON = Lesson(
    title="Monitoring with Prometheus",
    summary="numbers over time, and an alert that matters",
    namespace="monitoring",
    setup=SETUP,
    steps=[
        Page(
            title="From the latest value to history",
            text="""
            `kubectl top` shows what is happening now. "Since when?" and "wake me if it breaks"
            take a program that keeps numbers. In the Kubernetes world, that is nearly always
            **Prometheus**.

            It works the other way round from Nagios or Zabbix agents that send in their
            values. Every program offers its numbers on a web page, usually `/metrics`, and
            Prometheus fetches them:

            ```diagram
             api Pod  /metrics ◀──┐
             api Pod  /metrics ◀──┼── Prometheus ──▶ queries, graphs (Grafana)
             ...                  │        │
                                  │        └──▶ alerts ──▶ Alertmanager ──▶ your phone
             API server ──────────┘
              "which Pods are there?"
            ```

            It asks the API server which Pods exist. So you never have to list your servers:
            new Pods are found, and old ones forgotten.

            The tutor has started a Prometheus in this namespace.
            """,
        ),
        Quiz(
            title="See the raw numbers",
            text="""
            Prometheus offers its own numbers too. Look at a few:

            ```
            kubectl exec deploy/prometheus -- wget -qO- http://localhost:9090/metrics | grep http_requests_total
            ```

            Each line is a **time series**: a name, labels in braces, and a value. Above them,
            a comment says of what `TYPE` they are. Which type?
            """,
            answers=["counter", "a counter"],
            hints=["The line begins with `# TYPE`."],
            explain="""
            A **counter**: it only goes up, and starts at 0 again when the program restarts. The
            value itself says little. What you want to know is how fast it goes up, and that is
            what `rate()` is for. The other common type is a **gauge**, which goes up and down,
            such as memory use.
            """,
        ),
        Quiz(
            title="Who doesn't answer?",
            text=f"""
            For everything it fetches, Prometheus itself records whether it worked: `up` is 1 or
            0. Ask for it:

            ```
            {QUERY} up
            ```

            (There is a web page too: run `kubectl port-forward deploy/prometheus 9090` in a
            shell of your own, and open http://localhost:9090.)

            One app has the value 0. Look at the label `app`. Which one?
            """,
            answers=["legacy"],
            hints=["The value is the number between `=>` and `@`."],
            explain="""
            `legacy`: it claims to have numbers on port 9999, but nothing listens there. `up ==
            0` is the most important alert there is. It also catches everything that is too
            broken to complain.
            """,
        ),
        Task(
            title="Let it find your app",
            text=f"""
            This Prometheus is set up to fetch from every Pod in the namespace that asks for it,
            with two annotations:

            ```
            metadata:
              annotations:
                prometheus.io/scrape: "true"
                prometheus.io/port: "9090"        # where /metrics is
            ```

            Write `api.yaml`, and apply it:

            - 2 Pods of `{APP_IMAGE}`, labelled `app=api`. The program listens on port **9898**,
              and has its numbers there too.
            - Clients reach it at `http://api`.
            - Prometheus finds both Pods.

            Check it with `up`, as before.
            """,
            check=check_api,
            solution=write_file("api.yaml", API_YAML) + "kubectl apply -f api.yaml\nkubectl rollout status deployment/api --timeout=180s",
            hints=[
                "Prometheus reads the annotations of the **Pods**. Where in a Deployment do you write what the Pods get?",
                "The values must be in quotes. Annotations are always text.",
                "The Service listens on port 80 and sends the traffic to 9898.",
            ],
            timeout=180,
        ),
        Page(
            title="Ask better questions",
            text="""
            The query language is called PromQL. Four steps get you a long way. Try each one:

            ```
            http_requests_total{app="api"}
            ```

            Only the series with this label. Each combination of Pod, method and status has its
            own.

            ```
            rate(http_requests_total{app="api"}[1m])
            ```

            How fast each one goes up: requests per second, as an average over the last minute.

            ```
            sum(rate(http_requests_total{app="api"}[1m]))
            ```

            All of them together.

            ```
            sum by (status) (rate(http_requests_total{app="api"}[1m]))
            ```

            Together, but one sum for each status code.

            Read them from the inside out: choose, make it a rate, add up. In that order, for
            `rate` has to see each counter by itself to notice when one starts again at 0.

            On the command line, put the query in single quotes:

            ```
            kubectl exec deploy/prometheus -- promtool query instant http://localhost:9090 'sum(rate(http_requests_total{app="api"}[1m]))'
            ```
            """,
        ),
        Quiz(
            title="Something fails",
            setup=CUSTOMERS,
            text="""
            Your api has customers now, and some of them get an error. All Pods are `Running`
            and Ready, so `kubectl get pods` doesn't help you.

            Which status code do the failed requests have? Ask for the requests per second,
            for each status.
            """,
            answers=["503"],
            hints=[
                "The last query on the previous page.",
                "Codes from 500 up are errors on the server's side.",
            ],
            explain="""
            503, for about one request in five. Kubernetes can't know this: its probes ask for
            one page, and that one works. Only numbers from the program itself show what
            customers get.
            """,
        ),
        Task(
            title="Write an alert",
            text="""
            Rules for alerts are kept in a file. This one goes off when a target hasn't
            answered for a minute:

            ```
            groups:
              - name: basics
                rules:
                  - alert: TargetDown
                    expr: up == 0              # a query; every result is a problem
                    for: 1m                    # only if it lasts
                    labels:
                      severity: warning
                    annotations:
                      summary: A target does not answer.
            ```

            Write `rules.yaml`: a **ConfigMap** `alert-rules` with a key `shop.yaml` that
            contains such a file, with one alert:

            - It is called `ApiErrors`.
            - It goes off when more than 5% of the requests to `api` get a status of 500 or
              higher, for `30s`.

            Our Prometheus reads this ConfigMap only when it starts, so restart it after you
            have applied the file. See the state with:

            ```
            kubectl exec deploy/prometheus -- promtool query instant http://localhost:9090 ALERTS
            ```
            """,
            check=check_alert,
            solution=write_file("rules.yaml", RULES) + "kubectl apply -f rules.yaml\nkubectl rollout restart deployment/prometheus\nkubectl rollout status deployment/prometheus --timeout=120s",
            hints=[
                "First find the expression, as a query: errors per second divided by all requests per second.",
                "`status=~\"5..\"` matches everything that begins with 5. So: `sum(rate(http_requests_total{app=\"api\", status=~\"5..\"}[1m])) / sum(rate(http_requests_total{app=\"api\"}[1m])) > 0.05`",
                "In the ConfigMap, the file is a text over several lines: `shop.yaml: |`, with everything below it indented.",
                "Check the file: `kubectl exec deploy/prometheus -- promtool check rules /etc/prometheus/rules/shop.yaml`",
            ],
            timeout=240,
        ),
        Task(
            title="Make it stop",
            text="""
            The customers ask for a page that the api can't deliver. (We play both sides here:
            the "customers" are a Deployment.) Look at what they ask for, and stop the requests
            that fail, but keep the customers.

            Then wait for the alert to go away by itself. Don't touch the rule.
            """,
            check=check_quiet,
            solution="kubectl get deployment customers -o yaml | sed 's|status/503|/|' | kubectl apply -f -\nkubectl rollout status deployment/customers --timeout=60s",
            hints=[
                "`kubectl get deployment customers -o yaml` shows the command that they run.",
                "`kubectl edit deployment customers`. Which of the five paths is the bad one?",
            ],
            timeout=240,
        ),
        Page(
            title="What should wake you up?",
            text="""
            It is easy to make a hundred alerts, and after a week nobody reads them. A rule of
            thumb: **alert on what customers notice**, and look for the cause afterwards.

            | Wake me up | Only a graph |
            |---|---|
            | many requests fail | a Pod has restarted |
            | answers take too long | CPU is at 90% |
            | the disk is full in four hours | the disk is 70% full |
            | the backup hasn't run for two days | a node is busy |

            Four numbers cover most services: how much traffic, how many errors, how long the
            answers take, and how full it is.

            You wouldn't write this Prometheus yourself in a real cluster. The Helm chart
            `kube-prometheus-stack` installs Prometheus, Alertmanager, Grafana and good
            standard alerts for Kubernetes itself. It uses an operator: instead of annotations
            you write a `ServiceMonitor`, and instead of our ConfigMap a `PrometheusRule`. The
            contents are what you have learned here.

            **Logs** are a separate matter. `kubectl logs` forgets them when the Pod goes. To
            keep them, run a DaemonSet that collects them, and a store such as Loki.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            ```diagram
             Prometheus ──asks──▶ API server: which Pods, with which annotations?
                        ──uses──▶ ServiceAccount ◀── RoleBinding ──▶ Role: read Pods
                        ──fetches──▶ /metrics of each Pod, directly by its IP
                        ──reads──▶ ConfigMap: settings and alert rules
            ```

            Everything in it is something you know: it is a Deployment, a ServiceAccount with a
            Role, and ConfigMaps. When a target is missing, check them in turn: the annotations
            on the Pod, the permission to list Pods, the port, and a NetworkPolicy that may be
            in the way.
            """,
        ),
        Quiz(
            title="Recall: how fast",
            text="""
            `http_requests_total` is at 48210. Which PromQL function turns it into requests per
            second?
            """,
            answers=["rate", "rate()", "irate"],
            explain="""
            `rate(http_requests_total[5m])`: how fast it has gone up over the last five minutes.
            """,
        ),
        Quiz(
            title="Recall: is it there at all",
            text="""
            Which metric does Prometheus record itself, to say whether a target answered?
            """,
            answers=["up"],
            explain="""
            `up`: 1 if it answered, 0 if not. A Pod that Prometheus never found has no `up` at
            all, so also check that the number of targets is what you expect.
            """,
        ),
    ],
)
