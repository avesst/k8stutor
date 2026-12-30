from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, require
from k8stutor.shop import write_file

NS = "netpol"
OTHER = "netpol-monitoring"


def reach(k, pod, ns=NS, url=f"http://web.{NS}"):
    """True if `pod` gets an HTTP answer from `url` within 2 seconds."""
    rc, _ = k.exec(pod, "wget", "-qO-", "-T", "2", url, ns=ns, timeout=20)
    return rc == 0


def expect_reach(k, pod, want: bool, ns=NS):
    got = reach(k, pod, ns)
    if got != want:
        who = f"`{pod}`" + (f" (namespace `{ns}`)" if ns != NS else "")
        if want:
            fail(f"{who} cannot reach `web`, but it should be allowed.")
        fail(f"{who} can still reach `web`, but it should be blocked.")


def check_deny(k):
    pol = require(k, "networkpolicy", "default-deny-ingress", what="NetworkPolicy")
    if dig(pol, "spec.podSelector.matchLabels") or dig(pol, "spec.podSelector.matchExpressions"):
        fail("`default-deny-ingress` selects only some pods. Use an empty `podSelector: {}` to select every pod in the namespace.")
    if "Ingress" not in dig(pol, "spec.policyTypes", []):
        fail("`default-deny-ingress` does not list `Ingress` under `policyTypes`.")
    if dig(pol, "spec.ingress"):
        fail("`default-deny-ingress` has `ingress` rules, so it allows something. A deny-all policy has none.")
    expect_reach(k, "frontend", False)
    return "Nothing can reach `web` any more. Not even the frontend."


def check_frontend(k):
    pol = require(k, "networkpolicy", "allow-frontend", what="NetworkPolicy")
    if dig(pol, "spec.podSelector.matchLabels", {}) != {"app": "web"}:
        fail("`allow-frontend` should select the web pods: `podSelector: {matchLabels: {app: web}}`.")
    expect_reach(k, "frontend", True)
    expect_reach(k, "intruder", False)
    return "`frontend` reaches `web`; `intruder` is still blocked."


def check_monitoring(k):
    require(k, "networkpolicy", "allow-monitoring", what="NetworkPolicy")
    expect_reach(k, "monitor", True, ns=OTHER)
    expect_reach(k, "intruder", False, ns=OTHER)
    expect_reach(k, "intruder", False)
    expect_reach(k, "frontend", True)
    return "Only `monitor` in the monitoring namespace gets through, plus `frontend`."


SETUP = f"""
kubectl create namespace {OTHER} --dry-run=client -o yaml | kubectl apply -f -
kubectl label namespace {OTHER} k8stutor=lesson --overwrite
kubectl apply -n {NS} -f - <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 2
  selector:
    matchLabels: {{app: web}}
  template:
    metadata:
      labels: {{app: web}}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports: [{{containerPort: 80}}]
---
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector: {{app: web}}
  ports: [{{port: 80}}]
---
apiVersion: v1
kind: Pod
metadata:
  name: frontend
  labels: {{role: frontend}}
spec:
  containers:
    - {{name: sh, image: "busybox:1.37", command: [sleep, infinity]}}
---
apiVersion: v1
kind: Pod
metadata:
  name: intruder
  labels: {{role: intruder}}
spec:
  containers:
    - {{name: sh, image: "busybox:1.37", command: [sleep, infinity]}}
EOF
kubectl apply -n {OTHER} -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: monitor
  labels: {{role: monitor}}
spec:
  containers:
    - {{name: sh, image: "busybox:1.37", command: [sleep, infinity]}}
---
apiVersion: v1
kind: Pod
metadata:
  name: intruder
  labels: {{role: intruder}}
spec:
  containers:
    - {{name: sh, image: "busybox:1.37", command: [sleep, infinity]}}
EOF
kubectl wait -n {NS} --for=condition=Ready pod --all --timeout=180s
kubectl wait -n {OTHER} --for=condition=Ready pod --all --timeout=180s
kubectl rollout status -n {NS} deployment/web --timeout=180s
"""

DEMO = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: vault
  labels: {app: vault}
spec:
  containers:
    - {name: nginx, image: "nginx:1.27-alpine"}
---
apiVersion: v1
kind: Service
metadata:
  name: vault
spec:
  selector: {app: vault}
  ports: [{port: 80}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: vault
spec:
  podSelector:
    matchLabels: {app: vault}
  policyTypes: [Ingress]
  ingress:
    - from:
        - podSelector:
            matchLabels: {role: intruder}
      ports:
        - {protocol: TCP, port: 80}
EOF
kubectl wait --for=condition=Ready pod/vault --timeout=120s >/dev/null
sleep 3
"""

DENY_YAML = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-ingress
spec:
  podSelector: {}
  policyTypes: [Ingress]
"""

FRONTEND_YAML = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-frontend
spec:
  podSelector:
    matchLabels:
      app: web
  policyTypes: [Ingress]
  ingress:
    - from:
        - podSelector:
            matchLabels:
              role: frontend
      ports:
        - protocol: TCP
          port: 80
"""

MONITORING_YAML = f"""
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-monitoring
spec:
  podSelector:
    matchLabels:
      app: web
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {OTHER}
          podSelector:
            matchLabels:
              role: monitor
"""

LESSON = Lesson(
    title="NetworkPolicy",
    summary="a firewall between Pods",
    namespace=NS,
    setup=SETUP,
    cleanup=f"kubectl delete namespace {OTHER} --ignore-not-found --wait=true",
    revision=2,
    steps=[
        Page(
            title="A flat network",
            text=f"""
            By default, every Pod can talk to every other Pod in the cluster, in every
            namespace. Picture one big LAN with no firewall. A **NetworkPolicy**
            changes that. It is a set of firewall rules that applies to the Pods its
            `podSelector` picks (by labels, as in lesson @n:labels@), not to IP addresses.

            The rules work like this:

            - A Pod that no policy selects accepts everything.
            - Once any policy selects a Pod for `Ingress`, everything incoming that no
              policy allows is dropped. The same goes for `Egress` and outgoing
              traffic.
            - Policies only allow; they add up, like several `ACCEPT` rules before a
              final `DROP`.

            Kubernetes itself only stores policies. The **CNI plugin** (the network
            driver) enforces them, typically with iptables, nftables or eBPF on each
            node. If the CNI does not support policies, they are silently ignored.
            kind's default CNI, kindnet, enforces them.

            The tutor set up this namespace: a `web` Deployment with a Service, and two
            busybox Pods, `frontend` and `intruder`. In a second namespace, `{OTHER}`,
            there are two more Pods: `monitor` and another `intruder`.

            ```diagram
            ┌─ namespace netpol ───────────┐  ┌─ netpol-monitoring ─┐
            │ frontend ──┐                 │  │                     │
            │            ├──▶ Service web  │◀─┼── monitor           │
            │ intruder ──┘    ▶ web Pods   │◀─┼── intruder          │
            └──────────────────────────────┘  └─────────────────────┘
             No policy yet: every arrow is allowed.
            ```
            """,
        ),
        Quiz(
            title="Is it open?",
            text="""
            Test from the `intruder` Pod. `-T 2` gives up after two seconds:

            ```
            kubectl exec intruder -- wget -qO- -T 2 http://web
            ```

            Can `intruder` reach `web`? (yes/no)
            """,
            answers=["yes", "y"],
            explain="""
            Nothing restricts traffic yet. The usual pattern is "deny by default, then
            allow what is needed", the same as a host firewall.
            """,
        ),
        Quiz(
            title="See one work",
            setup=DEMO,
            text="""
            The tutor has added a Pod `vault` with a Service, and a policy that protects it:

            ```
            apiVersion: networking.k8s.io/v1
            kind: NetworkPolicy
            metadata:
              name: vault
            spec:
              podSelector:                  # whom does it protect?
                matchLabels:
                  app: vault
              policyTypes: [Ingress]        # which direction? Ingress is incoming
              ingress:                      # what is let in, everything else is not
                - from:
                    - podSelector:          # Pods in this namespace, with this label
                        matchLabels:
                          role: intruder
                  ports:
                    - protocol: TCP
                      port: 80              # the port of the Pod, not of the Service
            ```

            Read it before you test. Which of the two Pods, `frontend` or `intruder`, gets
            through to `http://vault`? (`kubectl get pods --show-labels` shows who is who.)

            ```
            kubectl exec frontend -- wget -qO- -T 2 http://vault
            kubectl exec intruder -- wget -qO- -T 2 http://vault
            ```
            """,
            answers=["intruder"],
            hints=["The policy knows nothing about names. Look at the labels it lets in."],
            explain="""
            `intruder`, because of its label. For the other one, the connection doesn't fail
            right away: it times out. The packets are dropped without an answer, just like a
            firewall's `DROP`. That is how you tell a policy from a wrong port, which answers
            at once with "connection refused".
            """,
        ),
        Quiz(
            title="Predict: default deny",
            text="""
            Before the next step: you will apply a policy that selects every Pod in the
            namespace and allows no incoming traffic. Will `frontend` still reach `web`?
            (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. Once a policy selects a Pod, only traffic some policy allows gets in,
            and this one allows nothing. Allowing traffic back is the step after.
            """,
        ),
        Task(
            title="Default deny",
            text="""
            Write `deny.yaml`: a NetworkPolicy named `default-deny-ingress` that selects
            **every** Pod in the namespace and lets nothing in. Apply it, and test again:

            ```
            kubectl apply -f deny.yaml
            kubectl exec frontend -- wget -qO- -T 2 http://web
            ```

            The `wget` should now time out.
            """,
            check=check_deny,
            solution=write_file("deny.yaml", DENY_YAML) + "kubectl apply -f deny.yaml",
            hints=[
                "It is shorter than the policy of `vault`. If nothing is let in, which part isn't needed?",
                "An empty selector matches everything: `podSelector: {}`.",
            ],
        ),
        Task(
            title="Let the frontend in",
            text="""
            Write `allow-frontend.yaml`: a NetworkPolicy `allow-frontend` that protects the
            `web` Pods and lets in the Pod `frontend`, on TCP port 80 only. Find the labels
            with `kubectl get pods --show-labels`.

            ```
            kubectl exec frontend -- wget -qO- -T 2 http://web
            kubectl exec intruder -- wget -qO- -T 2 http://web
            ```

            ```diagram
            policies that select the web Pods:
              default-deny-ingress  all Pods: allow nothing in
              allow-frontend        role=frontend on TCP 80

            frontend (role=frontend) ──TCP 80──▶ ✔ web (app=web)
            intruder (role=intruder) ──────────▶ ✖ dropped
            ```

            The two policies add up: the default deny drops everything, and `allow-frontend`
            makes one exception.
            """,
            check=check_frontend,
            solution=write_file("allow-frontend.yaml", FRONTEND_YAML) + "kubectl apply -f allow-frontend.yaml",
            hints=[
                "The policy of `vault` has the shape you need. Which two labels differ?",
                "Policies take effect within a second or two. If `wget` fails, check how Kubernetes reads your file: `kubectl describe networkpolicy allow-frontend`.",
            ],
        ),
        Quiz(
            title="AND or OR?",
            text=f"""
            The most common NetworkPolicy mistake hides in one dash. Compare:

            ```diagram
            # (a)                                  # (b)
            from:                                  from:
              - namespaceSelector:                   - namespaceSelector:
                  matchLabels: {{team: ops}}               matchLabels: {{team: ops}}
                podSelector:                           - podSelector:
                  matchLabels: {{role: monitor}}           matchLabels: {{role: monitor}}
            ```

            In one of them, the entry means "pods labelled `role=monitor` **in**
            namespaces labelled `team=ops`". In the other, it means "**any** pod in a
            `team=ops` namespace, **or** pods labelled `role=monitor` in this
            namespace". Which one is the strict AND version? (a or b)
            """,
            answers=["a", "(a)"],
            hints=["Each `-` starts a separate list item, and list items are OR'ed."],
            explain="""
            In (a), both selectors sit in the same list item, so both must match. In
            (b), they are two items, and either one is enough. (b) is the usual way to
            open a namespace to far more than intended.
            """,
        ),
        Task(
            title="Allow another namespace",
            text=f"""
            The `monitor` Pod in namespace `{OTHER}` should reach `web`; the `intruder`
            in that namespace should not. Write `allow-monitoring.yaml` with a NetworkPolicy
            `allow-monitoring` that does that.

            Every namespace automatically carries the label
            `kubernetes.io/metadata.name=<its name>`:

            ```
            kubectl get namespace {OTHER} --show-labels
            kubectl apply -f allow-monitoring.yaml
            kubectl exec -n {OTHER} monitor -- wget -qO- -T 2 http://web.{NS}
            kubectl exec -n {OTHER} intruder -- wget -qO- -T 2 http://web.{NS}
            ```

            Note the address `web.{NS}`: a Service in another namespace is reached as
            `<service>.<namespace>` (lesson @n:services@).
            """,
            check=check_monitoring,
            solution=write_file("allow-monitoring.yaml", MONITORING_YAML) + "kubectl apply -f allow-monitoring.yaml",
            hints=[
                "Version (a) in the previous question is what you need.",
                f"`namespaceSelector: {{matchLabels: {{kubernetes.io/metadata.name: {OTHER}}}}}`",
                "Put `podSelector:` at the same indentation as `namespaceSelector:` (no dash in front), so both must match.",
                "If the other intruder gets through, you have written the OR version from the quiz.",
            ],
        ),
        Page(
            title="Egress and other things to know",
            text="""
            - **Egress** policies restrict outgoing traffic the same way. If you deny
              egress, remember to allow DNS (UDP and TCP port 53 to the `kube-dns`
              pods in `kube-system`). Otherwise every name lookup fails, and the error
              looks unrelated.
            - Policies match Pods and namespaces by label. For traffic from outside the
              cluster, use `ipBlock` with CIDRs.
            - Policies are stateful: allowing a connection in also allows its replies.
            - `kubectl describe networkpolicy` shows how Kubernetes reads your YAML.
              Use it to catch the AND/OR mistake.
            - Some CNIs (Cilium, Calico) add their own, richer policy types. The
              standard `NetworkPolicy` works across all CNIs that enforce policies.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            A NetworkPolicy combines two **selects** links: one for the Pods it
            protects and one for the peers it lets in:

            ```diagram
             NetworkPolicy ┄┄podSelector: app=api┄┄▶ Pods it protects
                           ┄┄from: app=web, namespaceSelector┄┄▶ Pods allowed in
            ```

            Like a Service, it works on labels, not IPs, so it follows Pods as they
            come and go. Unlike a Service, nothing in the control plane enforces it:
            the network plugin (CNI) on each node watches policies and programs the
            filtering. A Pod becomes "isolated" as soon as any policy selects it, and
            policies only ever add allowed traffic.
            """,
        ),
        Quiz(
            title="Recall: which link",
            text="""
            Which kind of link does a NetworkPolicy use to pick the Pods it protects:
            owns, selects or refers to?
            """,
            answers=["selects", "select", "selector", "selection", "labels", "label selector"],
            explain="""
            Selects, with an ordinary label selector.
            """,
        ),
        Quiz(
            title="Recall: who enforces",
            text="""
            Which component enforces NetworkPolicies on the nodes: kube-proxy, the CNI
            plugin or the API server?
            """,
            answers=["cni", "cni plugin", "the cni plugin", "the cni", "network plugin", "the network plugin", "kindnet", "kindnetd"],
            explain="""
            The CNI plugin. If a cluster's plugin does not support policies, they are
            stored but do nothing.
            """,
        ),
    ],
)
