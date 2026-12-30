import json

from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, pod_spec, require, require_pod_ready
from k8stutor.shop import write_file

NS = "rbac"
SA = f"system:serviceaccount:{NS}:viewer"
READ_VERBS = {"get", "list", "watch"}


def whoami(k):
    r = k.kubectl("auth", "whoami", "-o", "json")
    if r.returncode != 0:
        return []
    return [json.loads(r.stdout)["status"]["userInfo"]["username"]]


def check_sa(k):
    require(k, "serviceaccount", "viewer", what="ServiceAccount")
    return "ServiceAccount `viewer` exists. It can authenticate, but it may not do anything yet."


def check_role(k):
    role = require(k, "role", "pod-reader", what="Role")
    rules = role.get("rules") or []
    pod_rules = [r for r in rules if "pods" in r.get("resources", []) and "" in r.get("apiGroups", [""])]
    if not pod_rules:
        fail("Role `pod-reader` has no rule for `pods` in the core API group (`apiGroups: [\"\"]`).")
    verbs = {v for r in pod_rules for v in r.get("verbs", [])}
    if "*" in verbs or verbs - READ_VERBS:
        fail(f"Role `pod-reader` allows {sorted(verbs)} on pods. Read-only means only get, list and watch.")
    if verbs != READ_VERBS:
        fail(f"Role `pod-reader` allows {sorted(verbs)} on pods; it should allow get, list and watch.")
    others = [r for r in rules if r not in pod_rules]
    if others:
        fail("Role `pod-reader` has extra rules besides the one for pods. Keep it to pods only.")
    return "Role `pod-reader` allows reading pods, and nothing else."


def check_binding(k):
    rb = require(k, "rolebinding", "viewer-pod-reader", what="RoleBinding")
    ref = rb.get("roleRef", {})
    if ref.get("kind") != "Role" or ref.get("name") != "pod-reader":
        fail(f"RoleBinding `viewer-pod-reader` points at {ref.get('kind')} `{ref.get('name')}`; it should point at Role `pod-reader`.")
    subjects = rb.get("subjects") or []
    if not any(s.get("kind") == "ServiceAccount" and s.get("name") == "viewer" and s.get("namespace", NS) == NS for s in subjects):
        fail(f"RoleBinding `viewer-pod-reader` does not list ServiceAccount `viewer` (namespace `{NS}`) as a subject.")
    if not k.can_i("list", "pods", SA):
        fail("The API server still says `viewer` cannot list pods. Check the binding's subject and namespace.")
    if k.can_i("delete", "pods", SA):
        fail("`viewer` can delete pods. That is more than read-only; check the Role's verbs.")
    return "`viewer` can now list pods in `rbac`, and still cannot delete them."


def check_client(k):
    pod = require(k, "pod", "client")
    sa = pod_spec(pod).get("serviceAccountName", "default")
    if sa != "viewer":
        fail(f"Pod `client` runs as ServiceAccount `{sa}`; set `serviceAccountName: viewer`. "
             "A Pod's ServiceAccount cannot be changed after creation: delete the Pod and apply again.")
    require_pod_ready(k, "client")
    rc, out = k.exec("client", "sh", "-c", API_CALL.format(path=f"/api/v1/namespaces/{NS}/pods"))
    if rc != 0 or '"kind": "PodList"' not in out and '"kind":"PodList"' not in out:
        fail(f"Pod `client` could not list pods through the API: {out[-200:]}")
    return "Pod `client` lists pods through the API with its own token."


def check_nodes(k):
    cr = require(k, "clusterrole", "k8stutor-node-reader", ns=None, what="ClusterRole")
    verbs = {v for r in cr.get("rules") or [] if "nodes" in r.get("resources", []) for v in r.get("verbs", [])}
    if not verbs:
        fail("ClusterRole `k8stutor-node-reader` has no rule for `nodes`.")
    if "*" in verbs or verbs - READ_VERBS:
        fail(f"ClusterRole `k8stutor-node-reader` allows {sorted(verbs)} on nodes; keep it to get, list and watch.")
    require(k, "clusterrolebinding", "k8stutor-viewer-nodes", ns=None, what="ClusterRoleBinding")
    if not k.can_i("list", "nodes", SA, ns=None):
        fail("`viewer` still cannot list nodes. Does the ClusterRoleBinding name ServiceAccount `rbac/viewer`?")
    return "`viewer` can list nodes cluster-wide."


# Runs inside the client Pod: call the API with the Pod's mounted ServiceAccount token.
API_CALL = (
    'D=/var/run/secrets/kubernetes.io/serviceaccount; '
    'wget -qO- -T 5 --no-check-certificate --header "Authorization: Bearer $(cat $D/token)" '
    'https://kubernetes.default.svc{path}'
)

ROLE_YAML = """
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: pod-reader
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list", "watch"]
"""

CLIENT_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: client
spec:
  serviceAccountName: viewer
  containers:
    - name: client
      image: busybox:1.37
      command: ["sleep", "infinity"]
"""

LESSON = Lesson(
    title="ServiceAccounts and RBAC",
    summary="who may do what in the API",
    namespace=NS,
    cleanup="""
kubectl delete clusterrolebinding k8stutor-viewer-nodes --ignore-not-found
kubectl delete clusterrole k8stutor-node-reader --ignore-not-found
""",
    steps=[
        Page(
            title="Authentication and authorization",
            text="""
            Every API request goes through two gates, like logging in to a Linux box and
            then hitting file permissions or sudoers:

            - **Authentication**: who are you? Kubernetes has **no User objects**.
              Human users are names asserted by a client certificate or an OIDC token,
              much like an LDAP account the box itself does not store.
            - **Authorization**: may you do this? Usually **RBAC** (role-based access
              control) decides.

            Programs running in Pods get an identity too: a **ServiceAccount**. That is
            a real API object in a namespace. Its token is mounted into every Pod at
            `/var/run/secrets/kubernetes.io/serviceaccount/`, and
            `system:serviceaccount:<namespace>:<name>` is its user name.

            ```diagram
            kubectl, or a Pod ──HTTPS──▶ kube-apiserver
                                            │
                 1 authentication ──────────┤ who are you?
                   client cert, OIDC token, │
                   ServiceAccount token     │
                 2 authorization (RBAC) ────┤ may you do this?
                 3 admission control ───────┤ policies, defaults
                                            ▼
                                          etcd
            ```

            RBAC has four object types:

            - **Role**: a list of rules (verbs on resources) valid in one namespace.
            - **RoleBinding**: grants a Role to subjects (users, groups,
              ServiceAccounts) in that namespace.
            - **ClusterRole** and **ClusterRoleBinding**: the same, cluster-wide, and
              for cluster-scoped things such as nodes.

            RBAC only adds permissions: everything is denied until a binding allows
            it, and there are no "deny" rules. Think of a sudoers file that only has
            `ALLOW` lines.
            """,
        ),
        Quiz(
            title="Who are you?",
            text="""
            Ask the API server who it thinks you are:

            ```
            kubectl auth whoami
            ```

            What is your user name?
            """,
            answers=whoami,
            hints=["Look at the `Username` row."],
            explain="""
            You are in the group `system:masters` (or a group bound to `cluster-admin`),
            which may do anything. That is the cluster's root, which is why the tutor
            gives you a throwaway cluster. kind generated a client certificate for you;
            see the `users:` section of the kubeconfig (`kubectl config view`).
            """,
        ),
        Task(
            title="Create a ServiceAccount",
            text="""
            Create a ServiceAccount called `viewer` in this lesson's namespace:

            ```
            kubectl create serviceaccount viewer
            kubectl get serviceaccounts
            ```

            Every namespace also has a `default` ServiceAccount. Pods that do not name
            one run as `default`.
            """,
            check=check_sa,
            solution="kubectl create serviceaccount viewer",
            hints=["`kubectl create serviceaccount viewer`"],
        ),
        Quiz(
            title="Ask before you try",
            text="""
            As an admin you can **impersonate** any identity with `--as`, which makes
            testing permissions easy, much like `sudo -l -U someone`:

            ```
            kubectl auth can-i list pods --as=system:serviceaccount:rbac:viewer
            ```

            What does it answer?
            """,
            answers=["no"],
            hints=["Run the command; the answer is one word."],
            explain="""
            A fresh ServiceAccount can authenticate, but nothing grants it any
            permission yet. `kubectl auth can-i --list --as=...` shows everything an
            identity may do.
            """,
        ),
        Task(
            title="Write a Role",
            revision=2,
            text="""
            A Role is a list of rules. This one comes with your cluster, and lets kubeadm read
            two ConfigMaps in `kube-system`. Each rule answers three questions:

            ```
            rules:
              - apiGroups: [""]              # in which API group? "" is the core group
                resources: ["configmaps"]    # which kinds, in plural
                resourceNames: ["kubeadm-config"]   # only these? (optional)
                verbs: ["get"]               # what may be done
            ```

            Write `role.yaml`: a Role `pod-reader` that allows **read-only** access to all
            Pods in this namespace, and nothing else. Reading means three verbs: `get` (one),
            `list` (all) and `watch` (follow changes, as `kubectl get -w` does).

            ```
            kubectl apply -f role.yaml
            kubectl describe role pod-reader
            ```

            `kubectl api-resources` shows the API group of every kind (the part before `/` in
            APIVERSION; no `/` means the core group). For the top of the file, ask
            `kubectl explain role`.
            """,
            check=check_role,
            solution=write_file("role.yaml", ROLE_YAML) + "kubectl apply -f role.yaml",
            hints=[
                "`apiVersion` is `rbac.authorization.k8s.io/v1`. A Role has no `spec`: `rules` is at the top level.",
                "The resource name is plural and lower case: `pods`.",
            ],
        ),
        Quiz(
            title="Predict: a Role alone",
            text="""
            Before the next step: the Role `pod-reader` now exists, but nothing binds it
            to anyone. Can the ServiceAccount `viewer` list Pods yet? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. A Role is only a list of permissions. A RoleBinding grants it to
            someone, which you do next.
            """,
        ),
        Task(
            title="Bind it",
            text="""
            A Role on its own does nothing. Grant it to the ServiceAccount with a
            RoleBinding called `viewer-pod-reader`:

            ```
            kubectl create rolebinding viewer-pod-reader --role=pod-reader --serviceaccount=rbac:viewer
            kubectl auth can-i list pods --as=system:serviceaccount:rbac:viewer
            kubectl auth can-i delete pods --as=system:serviceaccount:rbac:viewer
            ```

            ```diagram
            Role pod-reader                      ServiceAccount
            get, list, watch on pods             viewer (ns rbac)
                    ▲                                    ▲
                    │ roleRef                   subjects │
                    └── RoleBinding viewer-pod-reader ───┘
            ```

            Look at what the binding contains with `kubectl get rolebinding
            viewer-pod-reader -o yaml`: a `roleRef` (what is granted) and `subjects`
            (to whom).
            """,
            check=check_binding,
            solution="kubectl create rolebinding viewer-pod-reader --role=pod-reader --serviceaccount=rbac:viewer",
            hints=[
                "`--serviceaccount` takes `namespace:name`.",
                "`kubectl create rolebinding viewer-pod-reader --role=pod-reader --serviceaccount=rbac:viewer`",
            ],
        ),
        Task(
            title="Use the identity from a Pod",
            revision=2,
            text="""
            Write `client.yaml`: a Pod `client` that runs `busybox:1.37` with
            `sleep infinity`, with the identity of `viewer`. One field of the Pod's `spec`
            decides that. Find it with `kubectl explain pod.spec`.

            Then call the API from inside the Pod, with no kubectl, only the mounted token and
            `wget`:

            ```
            kubectl exec client -- ls /var/run/secrets/kubernetes.io/serviceaccount
            kubectl exec client -- sh -c 'wget -qO- --no-check-certificate --header "Authorization: Bearer $(cat /var/run/secrets/kubernetes.io/serviceaccount/token)" https://kubernetes.default.svc/api/v1/namespaces/rbac/pods'
            ```

            The JSON that comes back is the same data `kubectl get pods -o json`
            shows. (`--no-check-certificate` keeps the example short. A real client
            verifies the server with `ca.crt` from the same directory.)
            """,
            check=check_client,
            solution=write_file("client.yaml", CLIENT_YAML) + "kubectl apply -f client.yaml\nkubectl wait --for=condition=Ready pod/client --timeout=90s",
            hints=[
                "`kubectl explain pod.spec | grep -i serviceaccount`. Not the one that is marked as deprecated.",
                "If the Pod already exists with the wrong account, `kubectl delete pod client` and apply again. That field cannot be changed in place.",
            ],
        ),
        Quiz(
            title="Namespaces are a boundary",
            text="""
            Try the same call from the `client` Pod against another namespace:

            ```
            kubectl exec client -- sh -c 'wget -qO- --no-check-certificate --header "Authorization: Bearer $(cat /var/run/secrets/kubernetes.io/serviceaccount/token)" https://kubernetes.default.svc/api/v1/namespaces/kube-system/pods'
            ```

            Which HTTP status code does the API server return?
            """,
            answers=["403", "403 forbidden", "forbidden"],
            hints=["wget prints `server returned error: HTTP/1.1 ...`."],
            explain="""
            403 Forbidden: the token is valid (authentication passed), but the Role was
            only bound in `rbac`. A 401 would have meant "who are you?".
            """,
        ),
        Task(
            title="Cluster-wide: read nodes",
            text="""
            Nodes are not in any namespace, so a Role cannot cover them. Use a
            ClusterRole and a ClusterRoleBinding:

            ```
            kubectl create clusterrole k8stutor-node-reader --verb=get,list,watch --resource=nodes
            kubectl create clusterrolebinding k8stutor-viewer-nodes --clusterrole=k8stutor-node-reader --serviceaccount=rbac:viewer
            kubectl auth can-i list nodes --as=system:serviceaccount:rbac:viewer
            ```

            One pattern to know: a **RoleBinding** may also refer to a **ClusterRole**.
            That grants the ClusterRole's rules in one namespace only. Kubernetes ships
            reusable ClusterRoles such as `view`, `edit` and `admin` for exactly this
            purpose (`kubectl get clusterroles`). The tutor removes these two
            cluster-wide objects when you leave or reset the lesson.
            """,
            check=check_nodes,
            solution="""
kubectl create clusterrole k8stutor-node-reader --verb=get,list,watch --resource=nodes
kubectl create clusterrolebinding k8stutor-viewer-nodes --clusterrole=k8stutor-node-reader --serviceaccount=rbac:viewer
""",
            hints=[
                "Run the two `kubectl create` commands from the text, with exactly those names.",
            ],
        ),
        Page(
            title="Habits worth having",
            text="""
            - Give each application its own ServiceAccount, and bind only what it needs.
            - Prefer RoleBindings (one namespace) over ClusterRoleBindings.
            - Most Pods never talk to the API. Set `automountServiceAccountToken: false`
              so that a compromised container has no token to steal.
            - Audit with `kubectl auth can-i --list --as=...`, and be wary of `*` in
              verbs or resources, and of the verbs `escalate`, `bind` and
              `impersonate`, which let a holder grant itself more.
            - Being allowed to create Pods in a namespace effectively grants every
              Secret and ServiceAccount in it, because the Pod can mount them.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            RBAC is all **refers to** links, checked by the API server on every
            request:

            ```diagram
             Pod ──refers to──▶ ServiceAccount viewer ◀──subject── RoleBinding ──roleRef──▶ Role
                                                                                   (verbs on resources)
             every request ──▶ API server: who is it? may they do this? ──▶ allow or 403
            ```

            A Role on its own grants nothing, and a ServiceAccount on its own can do
            nothing: the RoleBinding is what joins them. Role and RoleBinding are
            namespaced; ClusterRole and ClusterRoleBinding cover the whole cluster and
            cluster-scoped objects like Nodes.
            """,
        ),
        Quiz(
            title="Recall: the join",
            text="""
            A Role lists permissions. Which kind of object gives them to a
            ServiceAccount?
            """,
            answers=["rolebinding", "role binding", "a rolebinding", "rolebindings"],
            explain="""
            A RoleBinding (or ClusterRoleBinding for cluster-wide access).
            """,
        ),
        Quiz(
            title="Recall: who checks",
            text="""
            Which component decides whether a request is allowed?
            """,
            answers=["kube-apiserver", "apiserver", "api server", "the api server", "api-server"],
            explain="""
            The API server, on every request, before anything is stored. That is why it
            is the only door to etcd (lesson @n:cluster@).
            """,
        ),
    ],
)
