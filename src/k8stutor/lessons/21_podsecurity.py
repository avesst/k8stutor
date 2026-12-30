from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, not_restricted, pod_spec, require, require_applied,
    require_deployment_ready,
)
from k8stutor.shop import SAFE_IMAGE, write_file

ENFORCE = "pod-security.kubernetes.io/enforce"

DEMO = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: careless
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
---
apiVersion: v1
kind: Pod
metadata:
  name: careful
spec:
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
EOF
kubectl wait --for=condition=Ready pod/careless pod/careful --timeout=120s >/dev/null
"""

ESCAPE = """
kubectl get pod escape >/dev/null 2>&1 || kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: escape
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      volumeMounts:
        - {name: node, mountPath: /node}
  volumes:
    - name: node
      hostPath: {path: /}
EOF
kubectl wait --for=condition=Ready pod/escape --timeout=120s >/dev/null
"""

SITE_YAML = f"""
apiVersion: apps/v1
kind: Deployment
metadata:
  name: site
spec:
  replicas: 2
  selector:
    matchLabels:
      app: site
  template:
    metadata:
      labels:
        app: site
    spec:
      securityContext:
        runAsNonRoot: true
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: nginx
          image: {SAFE_IMAGE}
          ports:
            - containerPort: 8080
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {{}}
"""

LEGACY = """
kubectl apply -f - >/dev/null 2>&1 <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: legacy
spec:
  replicas: 2
  selector:
    matchLabels: {app: legacy}
  template:
    metadata:
      labels: {app: legacy}
    spec:
      containers:
        - name: app
          image: busybox:1.37
          command: ["sleep", "infinity"]
EOF
"""


def node_name(k):
    p = k.get("pod", "escape")
    return [dig(p, "spec.nodeName")] if p else []


def check_site(k):
    d = require(k, "deployment", "site")
    require_applied(d, "site.yaml")
    problem = not_restricted(d)
    if problem:
        fail(f"The Pods of `site` don't meet the requirements yet: {problem}.")
    if dig(container(d), "securityContext.readOnlyRootFilesystem") is not True:
        fail("The container can still write to its own filesystem: `readOnlyRootFilesystem: true` is missing.")
    if not any("emptyDir" in v for v in pod_spec(d).get("volumes", [])):
        fail("nginx needs one place where it can write, `/tmp`. Give it an `emptyDir` there.")
    require_deployment_ready(k, "site", replicas=2)
    return "nginx runs without root, without capabilities, and on a read-only filesystem."


def check_enforced(k):
    ns = require(k, "namespace", k.ns, ns=None)
    got = labels(ns).get(ENFORCE)
    if got != "restricted":
        fail(f"Namespace `{k.ns}` has `{ENFORCE}={got}`; set it to `restricted`." if got
             else f"Namespace `{k.ns}` has no label `{ENFORCE}` yet.")
    return "From now on, the API server refuses Pods here that don't meet the `restricted` standard."


def check_legacy(k):
    check_enforced(k)
    require_deployment_ready(k, "legacy", replicas=2)
    return "`legacy` runs, and the namespace is still protected."


LESSON = Lesson(
    title="Pod security",
    summary="containers without root, and rules that enforce it",
    namespace="podsecurity",
    steps=[
        Page(
            title="A container is a process on the node",
            text="""
            A container isn't a virtual machine. It is a process on the node with a limited
            view, and the node's kernel is the only thing between it and everything else. So
            it matters what that process may do.

            By default it may do a lot: if the image doesn't say otherwise, it runs as
            **root**, user 0, the same number as root on the node. If an attacker gets into
            the program and finds a hole in the container, they are root outside it too.

            You know the remedies from systemd:

            | In a Pod | In a systemd unit |
            |---|---|
            | `runAsUser`, `runAsNonRoot` | `User=` |
            | `allowPrivilegeEscalation: false` | `NoNewPrivileges=yes` |
            | `capabilities: {drop: ["ALL"]}` | `CapabilityBoundingSet=` |
            | `readOnlyRootFilesystem: true` | `ProtectSystem=strict` |
            | `seccompProfile: {type: RuntimeDefault}` | `SystemCallFilter=` |

            They all go in a `securityContext`.
            """,
        ),
        Quiz(
            title="See the difference",
            setup=DEMO,
            text="""
            The tutor has started two Pods with the same image. `careless` has no settings,
            `careful` has all of them:

            ```
            kubectl exec careless -- id
            kubectl exec careful -- id
            kubectl exec careless -- touch /test
            kubectl exec careful -- touch /test
            ```

            Which user id does `careful` run as?
            """,
            answers=["10001", "uid=10001"],
            hints=["The number after `uid=`."],
            explain="""
            10001, an ordinary user without a name. The `touch` fails with "Read-only file
            system": even if someone gets in, they can't leave anything behind.
            """,
        ),
        Page(
            title="Read the manifest",
            text="""
            This is `careful`. There are two places for a `securityContext`: the Pod's applies
            to all its containers, and the container's own has more options.

            ```
            spec:
              securityContext:                      # for the whole Pod
                runAsNonRoot: true                  # refuse to start as root
                runAsUser: 10001                    # which user instead
                seccompProfile:
                  type: RuntimeDefault              # block unusual system calls
              containers:
                - name: app
                  image: busybox:1.37
                  securityContext:                  # for this container
                    allowPrivilegeEscalation: false # sudo and setuid don't work
                    readOnlyRootFilesystem: true
                    capabilities:
                      drop: ["ALL"]                 # none of root's special powers
            ```

            `runAsNonRoot` only checks, it doesn't change the user. If the image is built to
            run as an ordinary user, that is enough. If not, `runAsUser` picks one, but then
            the program has to cope with it: many images expect to write in directories that
            only root may write in.
            """,
        ),
        Quiz(
            title="Out of the container",
            setup=ESCAPE,
            text="""
            What about someone who may create Pods in your cluster? The Pod `escape` was made
            with an ordinary manifest. It has the node's whole disk as a volume (`hostPath`),
            and runs as root:

            ```
            kubectl exec escape -- ls /node
            kubectl exec escape -- cat /node/etc/hostname
            ```

            Whose host name is that? Answer with the name.
            """,
            answers=node_name,
            hints=["The second command prints it."],
            explain="""
            The node's. This Pod can read every Secret of every Pod there, or add an SSH key
            for root. So the right to create Pods without further rules is, in practice, root
            on the nodes. The next steps add those rules.
            """,
        ),
        Task(
            title="Write a hardened app",
            text=f"""
            Write `site.yaml`: a Deployment `site` with 2 Pods, labelled `app=site`, that
            meets all of this:

            - The container never runs as root, can't gain privileges, has no capabilities,
              and uses the runtime's seccomp profile.
            - Its filesystem is read-only. nginx does need to write in `/tmp`, so give it an
              empty directory there.

            The normal nginx image starts as root. Use `{SAFE_IMAGE}`, the same program
            built to run as an ordinary user. An ordinary user can't open port 80, so it
            listens on 8080.
            """,
            check=check_site,
            solution=write_file("site.yaml", SITE_YAML) + "kubectl apply -f site.yaml\nkubectl rollout status deployment/site --timeout=120s",
            hints=[
                "The image already picks a user, so `runAsNonRoot: true` is enough. Leave `runAsUser` out.",
                "The empty directory is an `emptyDir`, from lesson @n:storage@.",
                "If a Pod crashes, `kubectl logs deploy/site` shows what nginx couldn't do.",
            ],
        ),
        Task(
            title="Make it a rule",
            text=f"""
            Good settings help only if everyone uses them. Kubernetes has three ready-made
            standards, and checks them when a Pod is created:

            - `privileged`: everything is allowed.
            - `baseline`: stops the known ways out of the container, such as `hostPath`.
              Most images run unchanged.
            - `restricted`: also demands what you just wrote (except the read-only
              filesystem).

            You choose per namespace, with the label `{ENFORCE}`. Set this namespace to
            `restricted`:

            ```
            kubectl label namespace podsecurity {ENFORCE}=restricted
            ```

            Read the warning. Then try to get past it:

            ```
            kubectl run test --image=busybox:1.37 -- sleep infinity
            ```
            """,
            check=check_enforced,
            solution=f"kubectl label namespace podsecurity {ENFORCE}=restricted --overwrite",
            hints=["The command is in the text."],
        ),
        Quiz(
            title="Predict: what about a Deployment?",
            text="""
            The API server refused the Pod. Now suppose you apply a **Deployment** whose Pods
            break the same rules. Will `kubectl apply` succeed? (yes or no)
            """,
            answers=["yes", "y"],
            hints=["The rule is checked when a Pod is created. Who creates the Pods of a Deployment, and when?"],
            explain="""
            Yes, with a warning. The Deployment itself is only a record. The Pods are created
            later by another component, and that is where it goes wrong.
            """,
        ),
        Quiz(
            title="A Deployment without Pods",
            setup=LEGACY,
            text="""
            It has just happened. Someone deployed `legacy`, and didn't look at the warning:

            ```
            kubectl get deployment legacy
            kubectl get pods -l app=legacy
            ```

            There isn't even a failing Pod to look at. Find the event that says why. In which
            kind of object do you find it?
            """,
            answers=["replicaset", "replicasets", "a replicaset", "the replicaset", "rs"],
            hints=[
                "Who tries to create the Pods, and gets refused?",
                "`kubectl get events`, and look at the OBJECT column.",
            ],
            explain="""
            The ReplicaSet, because that is what creates the Pods: `kubectl describe
            replicaset -l app=legacy`. Remember this one. "The Deployment is there, but it has
            no Pods at all" nearly always means that something refused them: this standard, a
            quota, or a missing ServiceAccount.
            """,
        ),
        Task(
            title="Get it running",
            text="""
            Make `legacy` run with 2 Pods, without weakening the rule for the namespace. Its
            program doesn't need root.
            """,
            check=check_legacy,
            solution="""kubectl patch deployment legacy --type=strategic -p '
spec:
  template:
    spec:
      securityContext: {runAsNonRoot: true, runAsUser: 10001, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: app
          securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}}'
kubectl rollout status deployment/legacy --timeout=120s""",
            hints=[
                "`kubectl edit deployment legacy`. The event lists exactly what is missing.",
                "The busybox image doesn't pick a user itself. `runAsNonRoot` alone gives `CreateContainerConfigError`, so it needs `runAsUser` too.",
            ],
        ),
        Page(
            title="How this connects",
            text="""
            Lesson @n:rbac@ showed three gates in the API server. This was the third:

            ```diagram
             request ──▶ who are you? ──▶ may you do this? ──▶ is this object ok? ──▶ etcd
                         authentication   RBAC                 admission control
                                                               (Pod Security, quotas)
            ```

            RBAC decides who may create Pods, and admission decides which kinds of Pods. You
            need both: without the second, the right to create a Pod means root on the node.

            For an existing namespace, find out first what would break. Set `restricted` in
            the `warn` label (`pod-security.kubernetes.io/warn`) and leave `enforce` at
            `baseline`. Rules of your own, such as "only images from our registry", need a
            ValidatingAdmissionPolicy, or a tool such as Kyverno.
            """,
        ),
        Quiz(
            title="Recall: no Pods at all",
            text="""
            A Deployment asks for 3 Pods, and there are none, not even failing ones. The
            events of which kind of object do you read?
            """,
            answers=["replicaset", "replicasets", "a replicaset", "the replicaset", "rs"],
            explain="""
            The ReplicaSet's. It creates the Pods, so it is the one that gets refused.
            """,
        ),
        Quiz(
            title="Recall: the strictest standard",
            text="""
            Which of the three Pod Security Standards refuses containers that run as root?
            """,
            answers=["restricted"],
            explain="""
            `restricted`. `baseline` still allows root, but stops the known ways out of the
            container.
            """,
        ),
    ],
)
