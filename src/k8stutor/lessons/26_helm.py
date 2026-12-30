import json
import shutil
import subprocess

from k8stutor.kube import CONTEXT, dig, env
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, fail, require, require_deployment_ready
from k8stutor.shop import write_file

PODINFO = "oci://ghcr.io/stefanprodan/charts/podinfo"
PODINFO_VERSION = "6.9.2"

SETUP = """
command -v helm >/dev/null || { echo "This lesson needs the program helm, which is not installed. See https://helm.sh/docs/intro/install/, then open the lesson again."; exit 1; }
"""

VALUES = """
replicaCount: 2
ui:
  message: Hello from Helm
"""

CHART = {
    "greeter/Chart.yaml": """
apiVersion: v2
name: greeter
description: A web page with a greeting
version: 0.1.0
""",
    "greeter/values.yaml": """
greeting: Hello
""",
    "greeter/templates/configmap.yaml": """
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ .Release.Name }}-page
data:
  index.html: |
    <h1>{{ .Values.greeting }}</h1>
""",
    "greeter/templates/deployment.yaml": """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .Release.Name }}
spec:
  replicas: 1
  selector:
    matchLabels:
      app: {{ .Release.Name }}
  template:
    metadata:
      labels:
        app: {{ .Release.Name }}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          volumeMounts:
            - name: page
              mountPath: /usr/share/nginx/html
      volumes:
        - name: page
          configMap:
            name: {{ .Release.Name }}-page
""",
}

SERVICE = """
{{- if .Values.service.enabled }}
apiVersion: v1
kind: Service
metadata:
  name: {{ .Release.Name }}
spec:
  selector:
    app: {{ .Release.Name }}
  ports:
    - port: {{ .Values.service.port }}
      targetPort: 80
{{- end }}
"""


def helm(*args: str) -> subprocess.CompletedProcess:
    if not shutil.which("helm"):
        fail("The program `helm` is not installed. See https://helm.sh/docs/intro/install/.")
    return subprocess.run(["helm", "--kube-context", CONTEXT, *args], capture_output=True, text=True, env=env(), timeout=60)


def release(k, name: str) -> dict:
    r = helm("status", name, "-n", k.ns, "-o", "json")
    if r.returncode != 0:
        fail(f"There is no Helm release `{name}` in namespace `{k.ns}`.")
    s = json.loads(r.stdout)
    if dig(s, "info.status") != "deployed":
        fail(f"Release `{name}` has the status `{dig(s, 'info.status')}`.")
    return s


def revision(k) -> int:
    r = helm("status", "info", "-n", k.ns, "-o", "json")
    return json.loads(r.stdout)["version"] if r.returncode == 0 else 0


def podinfo(k) -> dict:
    ds = k.list("deployments", selector="app.kubernetes.io/name=info-podinfo") or [
        d for d in k.list("deployments") if "podinfo" in d["metadata"]["name"]]
    if not ds:
        fail("The release has no Deployment.")
    return require_deployment_ready(k, ds[0]["metadata"]["name"])


def message(d: dict) -> str | None:
    return next((e.get("value") for e in container(d).get("env", []) if e["name"] == "PODINFO_UI_MESSAGE"), None)


def check_installed(k):
    release(k, "info")
    podinfo(k)
    return "One command, and the app runs."


def check_values(k):
    release(k, "info")
    d = podinfo(k)
    if dig(d, "spec.replicas") != 2:
        fail(f"The release runs {dig(d, 'spec.replicas')} replicas; set the value for it to 2.")
    if message(d) != "Hello from Helm":
        fail(f"The message on the page is `{message(d)}`; it should be `Hello from Helm`.")
    return "The release has your values."


def check_rolled_back(k):
    release(k, "info")
    d = podinfo(k)
    if message(d) != "Hello from Helm" or dig(d, "spec.replicas") != 2:
        fail("The release doesn't have the values from before the bad upgrade yet.")
    if revision(k) < 4:
        fail("This is still the old revision. Wait for the tutor's upgrade, and then go back with `helm rollback`.")
    return "Back to the version that worked."


def check_chart(k):
    release(k, "hi")
    require_deployment_ready(k, "hi")
    rc, out = k.exec("deploy/hi", "cat", "/usr/share/nginx/html/index.html")
    if "Hej" not in out:
        fail(f"The page of `hi` says `{out[:80]}`; it should say `Hej`.")
    return "Your release `hi`, from a chart on your own disk."


def render(k, *args: str) -> str:
    from k8stutor.kube import STATE_DIR

    chart = next((p for p in (STATE_DIR / "workspace" / "helm" / "greeter", STATE_DIR / "selftest-workspace" / "helm" / "greeter")
                  if (p / "Chart.yaml").exists()), None)
    if not chart:
        fail("The directory `greeter` is not in the lesson's directory any more.")
    r = helm("template", "try", str(chart), *args)
    if r.returncode != 0:
        fail(f"`helm template` can't read the chart: {r.stderr.strip()[-250:]}")
    return r.stdout


def check_service(k):
    if "kind: Service" in render(k, "--set", "service.enabled=false"):
        fail("With `service.enabled=false`, the chart still makes a Service.")
    out = render(k, "--set", "service.enabled=true", "--set", "service.port=1234")
    if "kind: Service" not in out:
        fail("With `service.enabled=true`, the chart makes no Service.")
    if "port: 1234" not in out:
        fail("The Service doesn't use the value `service.port`.")
    if "name: try" not in out.split("kind: Service")[1]:
        fail("The Service should be named after the release, like the other objects.")
    release(k, "hi")
    svc = require(k, "service", "hi")
    if dig(svc, "spec.ports.0.port") != 8000:
        fail(f"Service `hi` listens on port {dig(svc, 'spec.ports.0.port')}; it should be 8000.")
    rc, out = k.exec("deploy/hi", "wget", "-qO-", "-T", "3", "http://hi:8000")
    if rc != 0:
        fail(f"`http://hi:8000` doesn't answer: {out[-150:]}")
    return "The chart has a new option, and your release uses it."


LESSON = Lesson(
    title="Helm",
    summary="install, upgrade and write packages",
    namespace="helm",
    setup=SETUP,
    files=CHART,
    steps=[
        Page(
            title="A package manager for the cluster",
            text="""
            Most software for Kubernetes is published as a **Helm** chart. Compare it to
            `dnf`:

            - A **chart** is the package: a set of manifests with holes in them.
            - **Values** fill the holes. They are the settings you may choose.
            - A **release** is an installed copy, with a name. You can install one chart
              several times.
            - Every install and upgrade makes a new **revision** of the release, and you can
              go back to an older one.

            ```diagram
             chart (templates) ─┐
                                ├─ helm ──▶ plain YAML ──▶ API server
             your values ───────┘                │
                                                 └──▶ revision 1, 2, 3 ... of release `info`
            ```

            Like Kustomize, Helm runs on your machine and sends ordinary YAML. Unlike `kubectl
            apply`, it remembers what it has installed, so it can remove things too.
            """,
        ),
        Task(
            title="Install a chart",
            text=f"""
            Install `podinfo`, a small demo app, as a release named `info`:

            ```
            helm install info {PODINFO} --version {PODINFO_VERSION}
            helm list
            kubectl get all
            ```

            (Run `helm` in your own shell: press `s`, or start `k8stutor shell`. It uses the
            same cluster and namespace as kubectl. In the tutor itself, put a `!` in front.)
            """,
            check=check_installed,
            solution=f"helm install info {PODINFO} --version {PODINFO_VERSION}\nkubectl wait --for=condition=Available deployment --all --timeout=180s",
            hints=["`helm install <release name> <chart>`"],
            timeout=180,
        ),
        Quiz(
            title="What did it install?",
            text="""
            Never install a chart without knowing what it does. Helm can show you the finished
            YAML of a release:

            ```
            helm get manifest info
            ```

            It made a Deployment and one other object. Which kind is the other one?
            """,
            answers=["service", "a service", "services"],
            hints=["`helm get manifest info | grep ^kind`"],
            explain="""
            A Service. There is nothing in there that you couldn't have written yourself.
            Before installing, `helm template <name> <chart>` shows the same without touching
            the cluster. Read it when you install someone else's chart, above all if it makes
            ClusterRoles.
            """,
        ),
        Task(
            title="Set your own values",
            text=f"""
            Which holes can you fill? A chart lists all its values, with their defaults:

            ```
            helm show values {PODINFO} --version {PODINFO_VERSION} | less
            ```

            Write a file `my-values.yaml` with only what you want to be different:

            - 2 replicas;
            - the message on the page is `Hello from Helm`.

            Then upgrade the release:

            ```
            helm upgrade info {PODINFO} --version {PODINFO_VERSION} -f my-values.yaml
            helm history info
            ```
            """,
            check=check_values,
            solution=write_file("my-values.yaml", VALUES)
            + f"helm upgrade info {PODINFO} --version {PODINFO_VERSION} -f my-values.yaml\nsleep 2\nkubectl rollout status $(kubectl get deployment -o name | grep podinfo) --timeout=120s",
            hints=[
                "Look at the beginning of the list: `replicaCount`, and `message` under `ui`.",
                "Keep the nesting: `ui:` on one line, and `message:` indented below it.",
                "Helm doesn't complain about a value that the chart doesn't know. If nothing happens, check the spelling.",
            ],
            timeout=180,
        ),
        Task(
            title="A bad upgrade",
            setup=f"""
helm status info >/dev/null 2>&1 || {{ echo "There is no release info yet. Finish the earlier steps first."; exit 1; }}
helm upgrade info {PODINFO} --version {PODINFO_VERSION} --reuse-values --set image.tag=9.9.9-oops >/dev/null
""",
            text="""
            Someone has upgraded your release, and the new Pods don't start:

            ```
            helm history info
            kubectl get pods
            ```

            Go back to the revision that worked. Find the number in the history.
            """,
            check=check_rolled_back,
            solution="helm rollback info 2\nsleep 2\nkubectl rollout status $(kubectl get deployment -o name | grep podinfo) --timeout=120s",
            hints=[
                "`helm rollback <release> <revision>`",
                "The history lists the oldest first. You want the last one before the bad upgrade.",
            ],
            timeout=180,
        ),
        Quiz(
            title="Where does Helm remember it?",
            text="""
            Look at the history again. The rollback is a new revision at the end, so nothing
            was lost. But where is it kept? Helm has no database and no server.

            ```
            kubectl get secrets,configmaps
            ```

            In which kind of object does Helm store each revision?
            """,
            answers=["secret", "secrets", "a secret"],
            hints=["Look for names with `sh.helm.release` in them."],
            explain="""
            In a Secret per revision, in the namespace of the release. So anyone with access
            to the namespace can use Helm on it, and if you delete the namespace, the release
            is gone too.
            """,
        ),
        Page(
            title="Inside a chart",
            text="""
            Now the other side. In your directory there is a small chart, `greeter`:

            ```
            greeter/
              Chart.yaml                   the package's name and version
              values.yaml                  the defaults
              templates/configmap.yaml     manifests with holes
              templates/deployment.yaml
            ```

            Look at the templates. A hole is written with double braces:

            ```
            metadata:
              name: {{ .Release.Name }}-page
            data:
              index.html: |
                <h1>{{ .Values.greeting }}</h1>
            ```

            - `.Release.Name` is the name you give when you install it. Using it in all names
              makes it possible to install the chart twice.
            - `.Values.greeting` comes from `values.yaml`, or from whoever installs it.

            A whole piece can also be optional:

            ```
            {{- if .Values.debug.enabled }}
            ...
            {{- end }}
            ```

            See what comes out with `helm template hi greeter`.
            """,
        ),
        Task(
            title="Install your own chart",
            text="""
            Install the chart `greeter` from your directory as a release `hi`, with the
            greeting `Hej` instead of `Hello`. Don't change the chart itself.
            """,
            check=check_chart,
            solution="helm install hi ./greeter --set greeting=Hej\nkubectl rollout status deployment/hi --timeout=120s",
            hints=[
                "Give a directory instead of a URL: `./greeter`.",
                "Use a values file as before, or `--set greeting=Hej` for a single value.",
            ],
        ),
        Task(
            title="Extend the chart",
            text="""
            The page can't be reached: the chart has no Service. Add one, as an option.

            - `service.enabled` decides whether the chart makes a Service at all, and is
              `false` by default.
            - `service.port` is the port that clients use, `80` by default.
            - The Service is named after the release, and finds the Pods of that release.

            Then upgrade `hi`, so that it has a Service on port **8000**, and still says
            `Hej`.
            """,
            check=check_service,
            solution=write_file("greeter/templates/service.yaml", SERVICE)
            + "printf 'service:\\n  enabled: false\\n  port: 80\\n' >> greeter/values.yaml\n"
            + "helm upgrade hi ./greeter --set greeting=Hej --set service.enabled=true --set service.port=8000\nsleep 2",
            hints=[
                "You need a new file in `greeter/templates`, and two new values in `greeter/values.yaml`.",
                "First write an ordinary Service for `hi`. Then replace what should vary with `{{ ... }}`, and put `{{- if ... }}` and `{{- end }}` around it.",
                "Which label do the Pods have? See `templates/deployment.yaml`.",
                "`helm template hi greeter --set service.enabled=true` shows the result, or the mistake.",
            ],
        ),
        Page(
            title="Helm or Kustomize?",
            text="""
            | | Kustomize | Helm |
            |---|---|---|
            | How | changes finished YAML | fills in templates |
            | You can change | anything | what the chart's author has foreseen |
            | Remembers what it installed | no | yes, so it can roll back and remove |
            | Good for | your own apps | other people's software |

            That is a sensible division of labour: Helm for what you install, Kustomize for
            what you write. A chart with a hundred options is hard to read, and even harder to
            write.

            Three habits with other people's charts:

            - Always give a version. Otherwise you get whatever is newest that day.
            - Keep your values in a file, in git.
            - Before an upgrade, compare. `helm template` with the old and the new version,
              and `diff` between them, shows what will really change.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            ```diagram
             release info, revision 4
                  │ recorded in Secret sh.helm.release.v1.info.v4
                  ▼
             Deployment ━━owns━━▶ ReplicaSet ━━owns━━▶ Pods
             Service
            ```

            Helm is finished as soon as it has sent the YAML. From there on, it is the same
            controllers and the same faults as always. The release says `deployed` even if no
            Pod ever starts, unless you add `--wait`.

            Clean up when you like: `helm uninstall info` removes everything that belongs to
            the release.
            """,
        ),
        Quiz(
            title="Recall: an installed copy",
            text="""
            What does Helm call an installed copy of a chart?
            """,
            answers=["release", "a release"],
            explain="""
            A release. It has a name and a history of revisions.
            """,
        ),
        Quiz(
            title="Recall: read before you install",
            text="""
            Which `helm` subcommand shows the finished YAML of a chart without installing it?
            """,
            answers=["template", "helm template"],
            explain="""
            `helm template <name> <chart>`. For a release that is already installed, it is
            `helm get manifest <release>`.
            """,
        ),
    ],
)
