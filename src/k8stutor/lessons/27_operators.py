from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, require, require_applied, require_deployment_ready
from k8stutor.shop import write_file

SYSTEM = "website-system"

WEBSITE_CRD = """
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: websites.k8stutor.example
spec:
  group: k8stutor.example
  scope: Namespaced
  names:
    kind: Website
    plural: websites
    singular: website
  versions:
    - name: v1
      served: true
      storage: true
      subresources:
        status: {}
      additionalPrinterColumns:
        - {name: Copies, type: integer, jsonPath: .spec.copies}
        - {name: Ready, type: integer, jsonPath: .status.readyCopies}
      schema:
        openAPIV3Schema:
          type: object
          required: [spec]
          properties:
            spec:
              type: object
              required: [title]
              properties:
                title:
                  type: string
                  description: The text on the page.
                copies:
                  type: integer
                  minimum: 1
                  maximum: 5
                  default: 1
                  description: How many Pods serve the page.
            status:
              type: object
              properties:
                readyCopies:
                  type: integer
"""

# The whole operator. Kept short, because the learner reads it.
OPERATOR = '''
import json, ssl, time, urllib.request

DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
TLS = ssl.create_default_context(cafile=DIR + "/ca.crt")
SITES = "/apis/k8stutor.example/v1"


def api(method, path, body=None):
    kind = "merge-patch" if path.endswith("/status") else "apply-patch"
    request = urllib.request.Request(
        "https://kubernetes.default.svc" + path, method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": "Bearer " + open(DIR + "/token").read(),
                 "Content-Type": f"application/{kind}+{'json' if kind == 'merge-patch' else 'yaml'}"})
    with urllib.request.urlopen(request, context=TLS, timeout=10) as response:
        return json.load(response)


def reconcile(site):
    """Make sure that everything a Website needs exists, and looks as it should."""
    name, ns, spec = site["metadata"]["name"], site["metadata"]["namespace"], site["spec"]
    meta = {"name": name, "ownerReferences": [{
        "apiVersion": site["apiVersion"], "kind": "Website", "name": name,
        "uid": site["metadata"]["uid"], "controller": True}]}
    start = "echo \\"<h1>$TITLE</h1>\\" > /usr/share/nginx/html/index.html; exec nginx -g 'daemon off;'"
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta, "spec": {
        "replicas": spec["copies"],
        "selector": {"matchLabels": {"website": name}},
        "template": {"metadata": {"labels": {"website": name}}, "spec": {"containers": [{
            "name": "nginx", "image": "nginx:1.27-alpine", "command": ["sh", "-c", start],
            "env": [{"name": "TITLE", "value": spec["title"]}]}]}}}}
    service = {"apiVersion": "v1", "kind": "Service", "metadata": meta, "spec": {
        "selector": {"website": name}, "ports": [{"port": 80}]}}

    apply = "?fieldManager=website-operator&force=true"
    api("PATCH", f"/api/v1/namespaces/{ns}/services/{name}{apply}", service)
    done = api("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{name}{apply}", deployment)
    ready = done.get("status", {}).get("readyReplicas", 0)
    if site.get("status", {}).get("readyCopies") != ready:
        api("PATCH", f"{SITES}/namespaces/{ns}/websites/{name}/status", {"status": {"readyCopies": ready}})
        print(f"website {ns}/{name}: {ready} of {spec['copies']} ready", flush=True)


while True:
    try:
        for site in api("GET", SITES + "/websites")["items"]:
            site.setdefault("apiVersion", "k8stutor.example/v1")
            if not site["metadata"].get("deletionTimestamp"):
                reconcile(site)
    except Exception as e:
        print("will try again:", e, flush=True)
    time.sleep(2)
'''

SETUP = f"""
kubectl create namespace {SYSTEM} --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label namespace {SYSTEM} k8stutor=lesson --overwrite >/dev/null
kubectl apply -f - >/dev/null <<'EOF'
{WEBSITE_CRD.strip()}
EOF
kubectl wait --for=condition=Established crd/websites.k8stutor.example --timeout=30s >/dev/null
cat > .website.py <<'EOF'
{OPERATOR.strip()}
EOF
kubectl create configmap operator -n {SYSTEM} --from-file=website.py=.website.py --dry-run=client -o yaml | kubectl apply -f - >/dev/null
rm .website.py
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: ServiceAccount
metadata: {{name: website-operator, namespace: {SYSTEM}}}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {{name: k8stutor-website-operator}}
rules:
  - apiGroups: [k8stutor.example]
    resources: [websites, websites/status, websites/finalizers]
    verbs: [get, list, watch, patch, update]
  - apiGroups: ["", apps]
    resources: [services, deployments]
    verbs: [get, create, patch]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {{name: k8stutor-website-operator}}
roleRef: {{apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: k8stutor-website-operator}}
subjects:
  - {{kind: ServiceAccount, name: website-operator, namespace: {SYSTEM}}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {{name: website-operator, namespace: {SYSTEM}}}
spec:
  selector:
    matchLabels: {{app: website-operator}}
  template:
    metadata:
      labels: {{app: website-operator}}
    spec:
      serviceAccountName: website-operator
      containers:
        - name: operator
          image: python:3.13-alpine
          command: [python, /app/website.py]
          volumeMounts:
            - {{name: app, mountPath: /app}}
      volumes:
        - name: app
          configMap: {{name: operator}}
EOF
kubectl rollout status -n {SYSTEM} deployment/website-operator --timeout=180s >/dev/null
"""

HELLO = """
apiVersion: k8stutor.example/v1
kind: Website
metadata:
  name: hello
spec:
  title: Hello from a custom resource
"""

BLOG = """
apiVersion: k8stutor.example/v1
kind: Website
metadata:
  name: blog
spec:
  title: My blog
  copies: 2
"""

STALLED = f"""
kubectl scale -n {SYSTEM} deployment/website-operator --replicas=0 >/dev/null
kubectl wait -n {SYSTEM} --for=delete pod -l app=website-operator --timeout=60s >/dev/null
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: k8stutor.example/v1
kind: Website
metadata:
  name: news
spec:
  title: News
EOF
"""

CONTACT_CRD = """
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: contacts.k8stutor.example
spec:
  group: k8stutor.example
  scope: Namespaced
  names:
    kind: Contact
    plural: contacts
    singular: contact
  versions:
    - name: v1
      served: true
      storage: true
      schema:
        openAPIV3Schema:
          type: object
          properties:
            spec:
              type: object
              required: [team]
              properties:
                team:
                  type: string
                phone:
                  type: string
"""

CONTACT = """
apiVersion: k8stutor.example/v1
kind: Contact
metadata:
  name: shop
spec:
  team: web shop
  phone: 011-15 00 00
"""


def site_runs(k, name: str) -> dict:
    site = require(k, "website", name, what="Website")
    d = k.get("deployment", name)
    if d is None:
        fail(f"Website `{name}` exists, but it has no Deployment. Is the operator running? See `kubectl get pods -n {SYSTEM}`.")
    if not any(o.get("kind") == "Website" for o in d["metadata"].get("ownerReferences", [])):
        fail(f"Deployment `{name}` was not made by the operator. Delete it and wait a few seconds.")
    require_deployment_ready(k, name, replicas=dig(site, "spec.copies", 1))
    return site


def check_hello(k):
    site_runs(k, "hello")
    return "You created one object, and the operator made the rest."


def check_blog(k):
    site = site_runs(k, "blog")
    require_applied(site, "blog.yaml")
    if dig(site, "spec.copies") != 2:
        fail(f"Website `blog` has {dig(site, 'spec.copies')} copies; it should have 2.")
    if dig(site, "spec.title") != "My blog":
        fail(f"The title of `blog` is `{dig(site, 'spec.title')}`; it should be `My blog`.")
    return "Two copies of your blog, from seven lines of YAML."


def check_news(k):
    site_runs(k, "news")
    return "As soon as the operator was back, it caught up."


def check_contact(k):
    crd = require(k, "crd", "contacts.k8stutor.example", ns=None, what="CustomResourceDefinition")
    schema = dig(crd, "spec.versions.0.schema.openAPIV3Schema.properties.spec", {})
    props = schema.get("properties", {})
    if props.get("team", {}).get("type") != "string" or props.get("phone", {}).get("type") != "string":
        fail(f"The schema should have the text fields `team` and `phone` in `spec`; it has {sorted(props) or 'none'}.")
    if schema.get("required") != ["team"]:
        fail("`team` should be required, and `phone` should not.")
    if dig(crd, "spec.scope") != "Namespaced":
        fail("A Contact should belong to a namespace: `scope: Namespaced`.")
    c = require(k, "contacts.k8stutor.example", "shop", what="Contact")
    if not dig(c, "spec.team"):
        fail("Contact `shop` has no team.")
    return "Your cluster knows a new kind of object."


LESSON = Lesson(
    title="Custom resources and operators",
    summary="new kinds of objects, and programs that act on them",
    namespace="operators",
    setup=SETUP,
    cleanup=f"""
kubectl delete crd websites.k8stutor.example contacts.k8stutor.example --ignore-not-found --timeout=60s
kubectl delete clusterrole,clusterrolebinding k8stutor-website-operator --ignore-not-found
kubectl delete namespace {SYSTEM} --ignore-not-found --wait=true
""",
    files={"hello.yaml": HELLO},
    steps=[
        Page(
            title="You can add to the API",
            text=f"""
            Lesson @n:bigpicture@ said that Kubernetes is a database of records, with
            controllers that make them real. Both halves can be extended:

            - A **CustomResourceDefinition** (CRD) adds a new kind of record. After that,
              `kubectl get`, RBAC and everything else work with it.
            - An **operator** is a controller for such a kind: an ordinary program in an
              ordinary Pod, that watches the records and acts on them.

            ```diagram
             kind: Website             operator (a Pod)
             "title: Hello"  ──watch──▶ is there a Deployment and a Service for it?
                                        no: create them.  different: correct them.
                                                    │
                                                    ▼
                                         Deployment, Service ──▶ Pods
            ```

            That is how most of the software around Kubernetes works: databases, certificates,
            monitoring, GitOps. You have already used one. Gateway and HTTPRoute (lesson
            @n:ingress@) are custom kinds, and Envoy Gateway is their operator.

            For this lesson the tutor has made a small one. It adds the kind `Website`, and
            runs in the namespace `{SYSTEM}`.
            """,
        ),
        Task(
            title="See one work",
            text="""
            `hello.yaml` is a Website. Look at it, apply it, and see what appears:

            ```
            !cat hello.yaml
            kubectl apply -f hello.yaml
            kubectl get websites
            kubectl get all
            ```

            Then see who made the Deployment. Look for `ownerReferences`:

            ```
            kubectl get deployment hello -o yaml
            ```
            """,
            check=check_hello,
            solution="kubectl apply -f hello.yaml\nkubectl wait --for=create deployment/hello --timeout=60s\nkubectl rollout status deployment/hello --timeout=120s",
            hints=["`kubectl apply -f hello.yaml`"],
        ),
        Quiz(
            title="Ask the API",
            text="""
            The definition of a kind includes a description of its fields. So `explain` works
            here too, just as for the built-in ones:

            ```
            kubectl explain website.spec
            ```

            Which field decides how many Pods serve the page?
            """,
            answers=["copies", "spec.copies"],
            hints=["Read the descriptions."],
            explain="""
            `copies`. Whenever you meet an unknown kind, start here: `kubectl api-resources`
            shows which kinds there are, and `kubectl explain` what they want.
            """,
        ),
        Task(
            title="Write a Website",
            text="""
            Write `blog.yaml`: a Website named `blog` with the title `My blog` and 2 copies.
            Apply it.

            When it works, see what happens if you ask for 50 copies.
            """,
            check=check_blog,
            solution=write_file("blog.yaml", BLOG) + "kubectl apply -f blog.yaml\nkubectl wait --for=create deployment/blog --timeout=60s\nkubectl rollout status deployment/blog --timeout=120s",
            hints=["`hello.yaml` shows the form, and `kubectl explain website.spec` the fields."],
        ),
        Quiz(
            title="Predict: delete the Deployment",
            text="""
            Suppose you delete the Deployment `blog`, but not the Website `blog`. Does the
            Deployment come back? (yes or no) Answer first, then try it.
            """,
            answers=["yes", "y"],
            explain="""
            Yes, within a few seconds. The operator compares the record with the world and
            corrects the difference, like the ReplicaSet in lesson @n:bigpicture@. To change
            something, you change the Website. What you change in the Deployment is undone.
            """,
        ),
        Quiz(
            title="A Website that nobody builds",
            setup=STALLED,
            text=f"""
            Someone has created a Website `news`. The record is there, but there is no
            Deployment and no error message:

            ```
            kubectl get websites
            kubectl get deployments
            kubectl describe website news
            ```

            Something is wrong elsewhere. Which Deployment, in the namespace `{SYSTEM}`, has
            no Pods?
            """,
            answers=["website-operator", "operator"],
            hints=[f"`kubectl get deployments -n {SYSTEM}`"],
            explain="""
            The operator itself. Without it, a Website is only a record, and the API server is
            quite happy with that. Remember it for every custom kind: "I created it, and
            nothing at all happens, not even an event" means that you should check whether its
            controller runs, and read its log.
            """,
        ),
        Task(
            title="Bring the operator back",
            text="""
            Get the operator running again, and watch it catch up. Its log shows what it does:

            ```
            kubectl logs -n website-system deploy/website-operator
            ```
            """,
            check=check_news,
            solution=f"kubectl scale -n {SYSTEM} deployment/website-operator --replicas=1\nkubectl rollout status -n {SYSTEM} deployment/website-operator --timeout=60s\nkubectl wait --for=create deployment/news --timeout=60s\nkubectl rollout status deployment/news --timeout=60s",
            hints=["It has been scaled to 0. `kubectl scale` with `-n website-system`."],
        ),
        Page(
            title="Read the operator",
            text=f"""
            It isn't magic. The whole program fits on one screen, and it is worth reading even
            if you don't write Python yourself:

            ```
            kubectl get configmap operator -n {SYSTEM} -o jsonpath='{{.data.website\\.py}}' | less
            ```

            At the bottom is the loop: every two seconds, fetch all Websites, and call
            `reconcile` for each. In `reconcile` it writes down the Deployment and the Service
            as they should be, and sends them to the API server. It doesn't check first
            whether they exist. Creating, correcting and "nothing to do" are the same
            operation.

            Real operators watch for changes instead of asking every two seconds, and they know
            a lot more about their subject: how to upgrade a database, or how to renew a
            certificate. That knowledge is what you install them for.

            It needs permissions, too. See what this one may do:

            ```
            kubectl describe clusterrole k8stutor-website-operator
            ```
            """,
        ),
        Task(
            title="Define a kind of your own",
            text="""
            At work you want to know whom to call when an app breaks. Make that a part of the
            cluster: a kind `Contact`, with the text fields `team` (required) and `phone`.

            This is the definition of `Website`, shortened:

            ```
            apiVersion: apiextensions.k8s.io/v1
            kind: CustomResourceDefinition
            metadata:
              name: websites.k8stutor.example     # must be <plural>.<group>
            spec:
              group: k8stutor.example
              scope: Namespaced
              names:
                kind: Website
                plural: websites
                singular: website
              versions:
                - name: v1
                  served: true
                  storage: true
                  schema:
                    openAPIV3Schema:
                      type: object
                      properties:
                        spec:
                          type: object
                          required: [title]
                          properties:
                            title:
                              type: string
                            copies:
                              type: integer
            ```

            Write `contact-crd.yaml` for your own kind, in the same group. Apply it. Then
            write `shop-contact.yaml`, a Contact named `shop`, and apply that too.
            """,
            check=check_contact,
            solution=write_file("contact-crd.yaml", CONTACT_CRD) + "kubectl apply -f contact-crd.yaml\nkubectl wait --for=condition=Established crd/contacts.k8stutor.example --timeout=30s\n"
            + write_file("shop-contact.yaml", CONTACT) + "kubectl apply -f shop-contact.yaml",
            hints=[
                "The plural is `contacts`, so the name is `contacts.k8stutor.example`.",
                "`phone` is a string too. As a number, it would lose its leading zero.",
                "The `apiVersion` of your Contact is the group and the version: `k8stutor.example/v1`.",
            ],
        ),
        Quiz(
            title="What happens to a Contact?",
            text="""
            Your Contact `shop` is stored. Which program acts on it, and does something in the
            cluster? Answer with its name, or `none`.
            """,
            answers=["none", "nothing", "no one", "nobody", "no"],
            explain="""
            None, and that is fine here. A CRD without a controller is simply a well-kept
            record: with a check of its fields, history in git, RBAC, and `kubectl get
            contacts -A` for whoever is on call.
            """,
        ),
        Page(
            title="Operators in real life",
            text="""
            The ones that you are most likely to meet:

            | Operator | Its kinds | What it knows |
            |---|---|---|
            | cert-manager | `Certificate`, `Issuer` | fetch and renew TLS certificates |
            | CloudNativePG | `Cluster`, `Backup` | replicate, fail over and back up PostgreSQL |
            | Prometheus Operator | `ServiceMonitor` | configure monitoring |
            | Flux, Argo CD | `Kustomization`, `Application` | keep the cluster equal to git |

            Two warnings:

            - **Deleting a CRD deletes every object of that kind**, and what they own. When
              you uninstall an operator, check what goes with it.
            - An operator is one more program that must be upgraded and may break. For one
              small database, a StatefulSet with a backup can be the wiser choice.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            ```diagram
             CRD ──defines──▶ kind Website
                                  │
             Website blog ━━owns━━▶ Deployment ━━owns━━▶ ReplicaSet ━━owns━━▶ Pods
                          ━━owns━━▶ Service
                 ▲
                 └── watched by the operator, which writes the `status`
            ```

            It is the same picture as in lesson @n:deployments@, with one more level on top.
            When something is wrong, go through it the same way: is the record right, what does
            its `status` say, does its controller run, and what does the controller's log say?
            """,
        ),
        Quiz(
            title="Recall: nothing happens",
            text="""
            You create a `Certificate`. It is stored, but nothing happens, and there are no
            events. What do you check first: the CRD or the operator?
            """,
            answers=["operator", "the operator", "controller", "the controller"],
            explain="""
            The operator. If the CRD were missing, you couldn't have created the object at all.
            """,
        ),
        Quiz(
            title="Recall: the dangerous command",
            text="""
            You run `kubectl delete crd websites.k8stutor.example`. Are the existing Websites
            deleted too? (yes or no)
            """,
            answers=["yes", "y"],
            explain="""
            Yes, all of them in all namespaces, with everything they own. Be as careful with
            CRDs as with namespaces.
            """,
        ),
    ],
)
