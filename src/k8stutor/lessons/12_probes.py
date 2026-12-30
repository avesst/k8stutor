from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, pod_ready, pod_state, pods_for,
    require, require_applied, require_deployment_ready,
)
from k8stutor.shop import write_file


def ready_endpoints(k, service: str) -> int:
    n = 0
    for s in k.list("endpointslices", selector=f"kubernetes.io/service-name={service}"):
        for e in s.get("endpoints") or []:
            if dig(e, "conditions.ready"):
                n += 1
    return n


def check_web(k):
    d = require(k, "deployment", "web")
    require_applied(d, "web.yaml")
    if labels(d["spec"]["template"]).get("app") != "web":
        fail("The Pods of `web` should have the label `app=web`. A selector can't be changed later: "
             "if apply refuses, delete the Deployment first.")
    probe = container(d).get("readinessProbe")
    if not probe:
        fail("The `web` container has no `readinessProbe`.")
    get = probe.get("httpGet")
    if not get:
        fail("The readiness probe should use `httpGet`.")
    if get.get("path") != "/":
        fail(f"The readiness probe requests path `{get.get('path')}`; it should request `/`.")
    if str(get.get("port")) != "80":
        fail(f"The readiness probe uses port `{get.get('port')}`; nginx listens on `80`.")
    if not container(d).get("livenessProbe"):
        fail("The `web` container has no `livenessProbe` yet.")
    require(k, "service", "web")
    require_deployment_ready(k, "web", replicas=2)
    n = ready_endpoints(k, "web")
    if n != 2:
        fail(f"Service `web` has {n} ready endpoints; wait until it has 2.")
    return "Both `web` Pods are Ready and listed as endpoints of Service `web`."


def check_one_unready(k):
    pods = pods_for(k, "app=web")
    ready = [p for p in pods if pod_ready(p)]
    if len(pods) != 2:
        fail(f"Expected 2 `web` Pods, found {len(pods)}. Run `kubectl get pods`; reset the lesson if needed.")
    if len(ready) == 2:
        fail("Both `web` Pods are still Ready. Delete `index.html` in one of them, then wait ~10 seconds.")
    if len(ready) == 0:
        fail("Both `web` Pods are unready. Break only one of them (delete one Pod to get a fresh one).")
    for p in pods:
        if dig(p, "status.containerStatuses.0.restartCount", 0) > 0 and not pod_ready(p):
            fail("The broken Pod restarted. That would be liveness, not readiness: did you change the probes?")
    n = ready_endpoints(k, "web")
    if n != 1:
        fail(f"Service `web` has {n} ready endpoints, not 1; wait a few seconds and check again.")
    return "One Pod is running but not Ready, and the Service stopped sending it traffic."


def endpoint_count(k):
    return [str(ready_endpoints(k, "web"))]


def check_healed(k):
    require_deployment_ready(k, "web", replicas=2)
    n = ready_endpoints(k, "web")
    if n != 2:
        fail(f"Service `web` has {n} ready endpoints; it should have 2 again.")
    return "Back to two Ready Pods behind the Service."


def check_api(k):
    d = require(k, "deployment", "api")
    probe = container(d).get("livenessProbe")
    if not probe:
        fail("Keep a liveness probe on `api`; fix it rather than delete it.")
    path = dig(probe, "httpGet.path")
    if path == "/healthz":
        fail("The liveness probe still requests `/healthz`, which nginx answers with 404.")
    require_deployment_ready(k, "api")
    for p in pods_for(k, dig(d, "spec.selector.matchLabels", {})):
        restarts = dig(p, "status.containerStatuses.0.restartCount", 0)
        if restarts:
            fail(f"Pod `{p['metadata']['name']}` has restarted {restarts} times. Is it a new Pod with the fixed probe? {pod_state(p)}")
    return "`api` is running, and its liveness probe passes."


DEMO = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo
spec:
  replicas: 1
  selector:
    matchLabels: {app: demo}
  template:
    metadata:
      labels: {app: demo}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          readinessProbe:
            httpGet: {path: /ready, port: 80}
            periodSeconds: 3
          livenessProbe:
            tcpSocket: {port: 80}
            periodSeconds: 5
EOF
kubectl wait --for=jsonpath='{.status.phase}'=Running pod -l app=demo --timeout=120s >/dev/null
"""

WEB_YAML = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 2
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports:
            - containerPort: 80
          livenessProbe:
            tcpSocket:
              port: 80
            periodSeconds: 5
          readinessProbe:
            httpGet:
              path: /
              port: 80
            periodSeconds: 3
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

API_SETUP = """
kubectl apply -f - <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 1
  selector:
    matchLabels:
      app: api
  template:
    metadata:
      labels:
        app: api
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          livenessProbe:
            httpGet:
              path: /healthz
              port: 80
            initialDelaySeconds: 2
            periodSeconds: 3
            failureThreshold: 2
EOF
"""

LESSON = Lesson(
    title="Health probes",
    summary="liveness, readiness and startup checks",
    namespace="probes",
    revision=2,
    steps=[
        Page(
            title="How Kubernetes knows an app is healthy",
            text="""
            By default the kubelet only knows whether the container's main process is
            running. A web server can be running and still be useless: deadlocked, out
            of database connections, or still loading a cache. **Probes** let the
            kubelet ask the application itself. They are like a monitoring check
            (Nagios, a load balancer health check), but attached to the container.

            - **livenessProbe**: "is it alive?" If it fails `failureThreshold` times in a
              row, the kubelet **kills and restarts** the container. Compare it to
              systemd's `WatchdogSec=`.
            - **readinessProbe**: "may it receive traffic?" If it fails, the Pod stays
              running but is **marked not ready** in the Service's EndpointSlice (lesson
              @n:services@), and gets no traffic until it passes again. Nothing is restarted.
            - **startupProbe**: "has it finished starting?" Liveness and readiness are
              paused until it passes once. Use it for slow starters, so that liveness
              does not kill them during boot.

            ```diagram
                          kubelet asks the container,
                             every periodSeconds
                                      │
                   ┌──────────────────┼──────────────────┐
                   ▼                  ▼                  ▼
             startupProbe       livenessProbe      readinessProbe
             "booted yet?"      "still alive?"     "may it serve?"
             until it passes,   fails N times:     fails: marked
             the other two      container is       not ready, no
             are paused         restarted          traffic, no
                                (RESTARTS +1)      restart
            ```

            Each probe is an `httpGet` (2xx/3xx is success), a `tcpSocket` (the port
            accepts connections), a `grpc` call, or an `exec` (a command whose exit
            code is 0).
            """,
        ),
        Quiz(
            title="See one work",
            setup=DEMO,
            text="""
            The tutor has started a Deployment `demo`: one nginx whose readiness probe asks
            for `/ready`. That page doesn't exist yet, so nginx answers 404:

            ```
            kubectl get pods -l app=demo
            kubectl describe pod -l app=demo
            ```

            Compare the READY and STATUS columns. Now create the page and watch the Pod:

            ```
            kubectl exec deploy/demo -- touch /usr/share/nginx/html/ready
            kubectl get pods -l app=demo -w
            ```

            Which STATUS did the Pod have while READY was still `0/1`?
            """,
            answers=["Running"],
            hints=["To see it again, delete the file: `kubectl exec deploy/demo -- rm /usr/share/nginx/html/ready`."],
            explain="""
            `Running`. That only means that the process has started. Whether the
            application works is a separate question, and only the probe answers it.
            """,
        ),
        Page(
            title="Read the manifest",
            text="""
            This is the container of `demo`. Probes belong to a container, next to its
            `image`:

            ```
            containers:
              - name: nginx
                image: nginx:1.27-alpine
                readinessProbe:            # may it receive traffic?
                  httpGet:                 # ask for a page: 2xx or 3xx is fine
                    path: /ready
                    port: 80               # the container's port, not the Service's
                  periodSeconds: 3         # ask every 3 seconds
                livenessProbe:             # is it alive?
                  tcpSocket:               # just connect
                    port: 80
                  periodSeconds: 5
            ```

            Both kinds of probe take the same fields. The most useful others:

            - `failureThreshold`: how many failures in a row before anything happens (3 if
              you don't say).
            - `timeoutSeconds`: how long to wait for an answer (1 if you don't say).
            - `initialDelaySeconds`: how long to wait before the first question.

            `kubectl explain pod.spec.containers.readinessProbe` lists them all.
            """,
        ),
        Task(
            title="Write an app with probes",
            text="""
            Write `web.yaml` from an empty file, with a Deployment and a Service:

            - 2 copies of `nginx:1.27-alpine`, labelled `app=web`.
            - Clients reach them at `http://web`.
            - A Pod gets traffic only while nginx answers requests for `/`.
            - A container whose port 80 no longer accepts connections is restarted.

            Apply it, and watch the READY column go from `0/1` to `1/1`:

            ```
            kubectl apply -f web.yaml
            kubectl get pods -w
            ```
            """,
            check=check_web,
            solution=write_file("web.yaml", WEB_YAML) + "kubectl apply -f web.yaml\nkubectl rollout status deployment/web --timeout=90s",
            hints=[
                "The third requirement is a readiness probe, the fourth a liveness probe.",
                "Write the Deployment and the Service first and get them running. Your `web.yaml` from the shop is a good reminder. Then add the probes.",
                "`kubectl describe pod <name>` shows probe failures under Events.",
            ],
        ),
        Quiz(
            title="Predict: a failing readiness probe",
            text="""
            Before the next step: you will break one Pod so its readiness probe fails.
            Will the kubelet restart that container? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. Readiness only decides whether the Pod gets traffic. Restarting is the
            liveness probe's job, later in this lesson.
            """,
        ),
        Task(
            title="Make one Pod unready",
            text="""
            Simulate a broken application: delete nginx's start page in **one** of the
            Pods. Its readiness probe (`GET /`) then gets a 403 instead of a 200.

            ```
            kubectl get pods -l app=web
            kubectl exec <one-pod-name> -- rm /usr/share/nginx/html/index.html
            kubectl get pods -l app=web -w
            ```

            After a few seconds, READY for that Pod drops to `0/1`, but STATUS stays
            `Running` and RESTARTS stays 0. Now look at the Service's endpoints:

            ```
            kubectl get endpointslices -l kubernetes.io/service-name=web
            kubectl get endpointslices -l kubernetes.io/service-name=web -o yaml
            ```

            The table still lists both IPs, because an unready Pod stays in the
            EndpointSlice. The YAML shows the difference: each address has
            `conditions`, and the broken Pod's say `ready: false`. kube-proxy reads
            that and sends it no traffic.
            """,
            check=check_one_unready,
            solution="""
pod=$(kubectl get pods -l app=web -o jsonpath='{.items[0].metadata.name}')
kubectl exec "$pod" -- rm /usr/share/nginx/html/index.html
""",
            hints=[
                "Copy one Pod name from `kubectl get pods -l app=web`, then `kubectl exec <name> -- rm /usr/share/nginx/html/index.html`.",
            ],
        ),
        Quiz(
            title="Who gets traffic?",
            text="""
            How many **ready** endpoints does Service `web` have now?

            ```
            kubectl describe service web
            kubectl get endpointslices -l kubernetes.io/service-name=web -o yaml
            ```
            """,
            answers=endpoint_count,
            hints=["`kubectl describe service web` lists ready addresses under `Endpoints:`."],
            explain="""
            This is the point of readiness: the Service only load-balances to Pods that
            say they are ready. During a rolling update (lesson @n:rollouts@), it keeps traffic
            away from new Pods until they can serve it.

            ```diagram
             Service web ──▶ EndpointSlice web
                             ├─ Pod A  Ready ✔ ─▶ gets traffic
                             └─ Pod B  Ready ✘    no traffic; keeps
                                                  running, no restart
            ```

            Note that readiness never **fixes** anything. The broken Pod would stay
            unready forever.
            """,
        ),
        Task(
            title="Replace the broken Pod",
            text="""
            Delete the unready Pod. The Deployment's ReplicaSet notices that one replica
            is missing and creates a fresh Pod from the template:

            ```
            kubectl delete pod <unready-pod-name>
            kubectl get pods -l app=web -w
            ```
            """,
            check=check_healed,
            solution="""
for p in $(kubectl get pods -l app=web -o name); do
  ready=$(kubectl get "$p" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')
  [ "$ready" = "True" ] || kubectl delete "$p" --wait=false
done
kubectl rollout status deployment/web --timeout=90s
sleep 5
""",
            hints=["The unready Pod shows `0/1` in `kubectl get pods`. Delete that one."],
        ),
        Quiz(
            title="A liveness probe gone wrong",
            text="""
            A Deployment named `api` just appeared. Its liveness probe is wrong, so the
            kubelet keeps killing a perfectly good nginx. Watch the RESTARTS column grow:

            ```
            kubectl get pods -l app=api -w
            kubectl describe pod -l app=api
            ```

            Read the Events at the bottom of `describe`. Which HTTP status code does the
            liveness probe get back?
            """,
            setup=API_SETUP,
            answers=["404"],
            hints=["Look for an event like `Liveness probe failed: HTTP probe failed with statuscode: ...`."],
            explain="""
            The probe asks for `/healthz`, which nginx does not serve. After 2 failures
            the kubelet restarts the container, and after a few restarts the Pod enters
            `CrashLoopBackOff`: the kubelet waits longer and longer (up to 5 minutes)
            between restarts. Remember this pattern for lesson @n:troubleshooting@.
            """,
        ),
        Task(
            title="Fix the liveness probe",
            text="""
            Change the liveness probe of Deployment `api` so that it requests `/`
            instead of `/healthz`. Some ways to do it:

            ```
            kubectl edit deployment api
            kubectl patch deployment api --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/livenessProbe/httpGet/path","value":"/"}]'
            ```

            Changing the Pod template makes the Deployment roll out a new Pod. The new
            Pod should keep RESTARTS at 0.
            """,
            check=check_api,
            solution="""
kubectl patch deployment api --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/livenessProbe/httpGet/path","value":"/"}]'
kubectl rollout status deployment/api --timeout=90s
""",
            hints=[
                "`kubectl edit deployment api` opens the live object in your editor. Find `path: /healthz` and change it to `path: /`.",
                "Old Pods keep their restart count. Wait until the new Pod has replaced them.",
            ],
        ),
        Page(
            title="Choosing probes",
            text="""
            Some rules of thumb:

            - Always add a **readiness** probe to anything behind a Service.
            - Be careful with **liveness**. Probe something cheap that only fails when a
              restart would actually help. A liveness check that calls the database
              restarts every Pod at once when the database has a hiccup.
            - For slow starters (a JVM, a large cache warm-up), add a **startupProbe**
              with a generous `failureThreshold × periodSeconds`, instead of a huge
              `initialDelaySeconds` on the liveness probe.

            ```
            startupProbe:
              httpGet: {path: /, port: 80}
              periodSeconds: 5
              failureThreshold: 30     # up to 150 s to start
            ```
            """,
        ),
        Page(
            title="How this connects",
            text="""
            Probes connect the kubelet to the rest of the chain you already know:

            ```diagram
             kubelet runs readinessProbe ──▶ Pod condition Ready=True/False
                                                    │
                          EndpointSlice marks which are ready ──▶ Service traffic  (lesson @n:services@)
                          Deployment waits for Ready during a rollout             (lesson @n:rollouts@)

             kubelet runs livenessProbe ──fails──▶ kubelet restarts the container
            ```

            Readiness takes a Pod out of rotation and leaves it alone. Liveness
            restarts it. Confusing the two is a common cause of restart loops, as you
            saw with the bad liveness probe.
            """,
        ),
        Quiz(
            title="Recall: who probes",
            text="""
            Which component runs the probes?
            """,
            answers=["kubelet", "the kubelet"],
            explain="""
            The kubelet on the Pod's node. The API server only stores the result.
            """,
        ),
        Quiz(
            title="Recall: where readiness is recorded",
            text="""
            A Pod's readiness probe fails. In which kind of object does kube-proxy
            read that the Pod should get no traffic?
            """,
            answers=["endpointslice", "endpointslices", "endpoint slice", "endpoints"],
            explain="""
            The EndpointSlice. The Pod's IP stays listed there, but with `ready: false`.
            """,
        ),
    ],
)
