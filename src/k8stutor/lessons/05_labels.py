from k8stutor.kube import Kube, dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, labels, require, require_pod_ready

EXTRA_NS = "labels-staging"

PODS = {
    "web-1": "app=shop,tier=frontend,env=prod",
    "web-2": "app=shop,tier=frontend,env=staging",
    "api-1": "app=shop,tier=backend,env=prod",
    "db-1": "app=shop,tier=db,env=prod",
    "blog-1": "app=blog,tier=frontend,env=staging",
}

SETUP = "\n".join(
    f"kubectl run {name} --image=busybox:1.37 --labels={lbl} -- sleep infinity >/dev/null 2>&1 || true"
    for name, lbl in PODS.items()
)


def count(selector):
    return lambda k: [str(len(k.list("pods", selector=selector)))]


def check_owner(k):
    shop = k.list("pods", selector="app=shop")
    if not shop:
        fail("No Pods with `app=shop` found. Was the lesson reset? Press r to reset the lesson.")
    missing = [p["metadata"]["name"] for p in shop if labels(p).get("owner") != "team-a"]
    if missing:
        fail(f"These `app=shop` Pods lack `owner=team-a`: {', '.join(missing)}. One command can label them all: use `-l`.")
    blog = k.get("pod", "blog-1")
    if blog and labels(blog).get("owner") == "team-a":
        fail("`blog-1` belongs to the blog, not the shop. Remove its label with `kubectl label pod blog-1 owner-`.")
    return f"All {len(shop)} shop Pods carry `owner=team-a`."


def check_annotation(k):
    pod = require(k, "pod", "db-1")
    val = dig(pod, "metadata.annotations", {}).get("backup")
    if val is None:
        fail("Pod `db-1` has no annotation `backup`. Use `kubectl annotate`, not `kubectl label`.")
    if val != "nightly":
        fail(f"Annotation `backup` on `db-1` is `{val}`; it should be `nightly`.")
    if "backup" in labels(pod):
        return "Annotation set. (`db-1` also has a `backup` label; that works, but annotations are the right place for it.)"
    return "Annotation `backup=nightly` is set on `db-1`."


def check_other_ns(k):
    if k.get("namespace", EXTRA_NS, ns=None) is None:
        fail(f"Namespace `{EXTRA_NS}` does not exist yet: `kubectl create namespace {EXTRA_NS}`.")
    pod = k.get("pod", "web", ns=EXTRA_NS)
    if pod is None:
        here = k.get("pod", "web")
        extra = " There is a `web` Pod in `labels`, though; you forgot `-n`." if here else ""
        fail(f"No Pod `web` in namespace `{EXTRA_NS}`.{extra}")
    require_pod_ready(Kube(EXTRA_NS), "web")
    return f"Pod `web` runs in `{EXTRA_NS}`. Same name as other Pods elsewhere, no conflict: names are unique per namespace."


LESSON = Lesson(
    title="Labels, selectors and namespaces",
    summary="how Kubernetes groups and finds things",
    namespace="labels",
    setup=SETUP,
    cleanup=f"kubectl delete namespace {EXTRA_NS} --ignore-not-found --wait=true",
    steps=[
        Page(
            title="Labels are how everything finds everything",
            text="""
            A **label** is a key/value pair in an object's metadata, such as `app=shop` or
            `env=prod`. Labels mean nothing to Kubernetes by themselves. But almost every
            relationship in Kubernetes is a **label selector**: a Deployment finds its
            Pods by label, a Service finds where to send traffic by label, and a
            NetworkPolicy picks the Pods it protects by label. There are no hard links
            between these objects, only queries.

            ```diagram
             Service shop                 selector: app=shop
                 │
                 ├──────▶ Pod   app=shop  tier=frontend    match
                 ├──────▶ Pod   app=shop  tier=backend     match
                 ╳        Pod   app=blog  tier=frontend    no match
            
             Deployments, Services and NetworkPolicies all find
             their Pods with a query like this, never by name.
            ```

            Compare it to grouping hosts in an Ansible inventory, except every object
            can be in many groups at once and the groups are dynamic queries.

            **Annotations** look similar but cannot be selected on. They hold
            non-identifying data for tools and humans: a git commit, a contact, a backup
            policy.

            The tutor has started five Pods in namespace `labels` with various labels.
            Look at them:

            ```
            kubectl get pods --show-labels
            kubectl get pods -L app,tier,env
            ```
            """,
        ),
        Quiz(
            title="Equality selectors",
            text="""
            `-l` (or `--selector`) filters by label. Commas mean AND, and `!=` negates:

            ```
            kubectl get pods -l app=shop
            kubectl get pods -l app=shop,env!=prod
            ```

            How many Pods have `tier=frontend`?
            """,
            answers=count("tier=frontend"),
            hints=["`kubectl get pods -l tier=frontend`"],
        ),
        Quiz(
            title="Set-based selectors",
            text="""
            Selectors also understand sets, and whether a key exists at all:

            ```
            kubectl get pods -l 'tier in (backend,db)'
            kubectl get pods -l 'env notin (prod)'
            kubectl get pods -l '!owner'          # Pods without an owner label
            ```

            Quote these, or the shell will interpret the parentheses and `!`.

            How many Pods are in `env=prod` **and** have a `tier` of either `backend` or
            `db`?
            """,
            answers=count("env=prod,tier in (backend,db)"),
            hints=["Combine both with a comma: `-l 'env=prod,tier in (backend,db)'`"],
        ),
        Task(
            title="Label many objects at once",
            text="""
            `kubectl label` adds or changes labels. It accepts a selector too, so you can
            change a whole group in one command:

            ```
            kubectl label pod web-1 owner=team-a                 # one Pod
            kubectl label pods -l app=shop owner=team-a          # every shop Pod
            kubectl label pod web-1 owner=team-b --overwrite     # change a value
            kubectl label pod web-1 owner-                       # remove a label
            ```

            Give every Pod with `app=shop` the label `owner=team-a`, and no other Pods.
            """,
            check=check_owner,
            solution="kubectl label pods -l app=shop owner=team-a --overwrite",
            hints=[
                "`kubectl label pods -l app=shop owner=team-a`",
                "If some Pods already have a different owner, add `--overwrite`.",
            ],
        ),
        Task(
            title="Annotations",
            text="""
            Annotations use the same syntax with `kubectl annotate`. Record that the
            database Pod is backed up nightly:

            ```
            kubectl annotate pod db-1 backup=nightly
            kubectl get pod db-1 -o jsonpath='{.metadata.annotations}{"\\n"}'
            ```

            Annotation values can be long (whole JSON documents). Tools such as kubectl
            itself, Argo CD and cert-manager keep their bookkeeping in annotations.
            """,
            check=check_annotation,
            solution="kubectl annotate pod db-1 backup=nightly --overwrite",
            hints=["`kubectl annotate pod db-1 backup=nightly`"],
        ),
        Task(
            title="Namespaces",
            text=f"""
            A **namespace** is a scope for names, permissions (lesson @n:rbac@) and quotas. It
            is not a security or network boundary by default: Pods in different
            namespaces can talk to each other freely until you add NetworkPolicies
            (lesson @n:netpol@). Think of directories: `/srv/shop/web` and `/srv/blog/web` can
            coexist.

            Some objects are not namespaced at all (Nodes, Namespaces themselves,
            PersistentVolumes): `kubectl api-resources --namespaced=false`.

            ```diagram
             cluster
             ├─ namespace labels          Pods, Services, ...
             ├─ namespace labels-staging  same names allowed here
             ├─ namespace kube-system     the control plane's Pods
             └─ cluster-scoped (no namespace):
                  Nodes, Namespaces, PersistentVolumes
            ```

            Create a namespace `{EXTRA_NS}` and run a Pod named `web` in it:

            ```
            kubectl create namespace {EXTRA_NS}
            kubectl run web -n {EXTRA_NS} --image=busybox:1.37 -- sleep infinity
            kubectl get pods -n {EXTRA_NS}
            ```

            The tutor deletes `{EXTRA_NS}` again when you leave or reset this lesson.
            """,
            check=check_other_ns,
            solution=f"""
kubectl create namespace {EXTRA_NS} --dry-run=client -o yaml | kubectl apply -f -
kubectl run web -n {EXTRA_NS} --image=busybox:1.37 -- sleep infinity
kubectl wait -n {EXTRA_NS} --for=condition=Ready pod/web --timeout=90s
""",
            hints=[
                "Every kubectl command takes `-n <namespace>`; without it you get the context's default namespace (`labels` here).",
            ],
        ),
        Quiz(
            title="Across all namespaces",
            text="""
            `-A` (`--all-namespaces`) lists objects from every namespace, and it combines
            with selectors:

            ```
            kubectl get pods -A -l app=shop
            kubectl get pods -A -l k8s-app=kube-dns
            ```

            How many Pods in the whole cluster carry the label `k8s-app=kube-dns`?
            """,
            answers=lambda k: [str(len(k.list("pods", ns="*", selector="k8s-app=kube-dns")))],
            hints=["`kubectl get pods -A -l k8s-app=kube-dns`"],
            explain="""
            Those are the CoreDNS Pods, the cluster's DNS server. Lesson @n:services@ shows how
            Services use it. To change kubectl's default namespace yourself (the tutor
            does this for you per lesson):

            ```
            kubectl config set-context --current --namespace=<name>
            ```
            """,
        ),
        Page(
            title="How this connects",
            text="""
            Labels are the material of the **selects** link. Every arrow drawn `┄┄▶`
            on the concept map is a label query:

            ```diagram
             ReplicaSet ┄┄ app=web ┄┄▶ Pods      which Pods to count
             Service    ┄┄ app=web ┄┄▶ Pods      where to send traffic
             NetworkPolicy ┄ app=db ┄▶ Pods      whom a rule protects  (lesson @n:netpol@)
            ```

            A query is evaluated again and again, so membership changes the moment a
            label changes, as you saw in lesson @n:bigpicture@. Annotations look similar but are
            never queried: they are notes for people and tools.

            Namespaces are a different thing: a scope for names (and for permissions
            and quotas), not a link between objects.
            """,
        ),
        Quiz(
            title="Recall: which link",
            text="""
            Which kind of link is built from labels: owns, selects or refers to?
            """,
            answers=["selects", "select", "selector", "selection", "labels", "label selector"],
            explain="""
            Selection: a saved search on labels, evaluated continuously.
            """,
        ),
        Quiz(
            title="Recall: annotations",
            text="""
            Can a selector match on an annotation? (yes or no)
            """,
            answers=["no", "n", "nope"],
            explain="""
            No. Only labels are indexed for selection. Put things you want to filter on
            in labels, and everything else (build info, tool settings) in annotations.
            """,
        ),
    ],
)
