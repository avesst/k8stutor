import base64

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, require, require_applied, require_pod_ready
from k8stutor.shop import write_file

SETUP = """
kubectl create secret generic db-credentials --from-literal=username=admin --from-literal=password=hunter2-k8s \\
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
"""

DEMO_YAML = """
apiVersion: v1
kind: ConfigMap
metadata:
  name: demo-config
data:
  LANGUAGE: sv
  motd: |
    Welcome to the demo.
    This whole text is one key.
---
apiVersion: v1
kind: Secret
metadata:
  name: demo-secret
stringData:
  TOKEN: abc123
---
apiVersion: v1
kind: Pod
metadata:
  name: demo
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      envFrom:
        - configMapRef:
            name: demo-config
      env:
        - name: API_TOKEN
          valueFrom:
            secretKeyRef:
              name: demo-secret
              key: TOKEN
      volumeMounts:
        - name: config
          mountPath: /etc/demo
  volumes:
    - name: config
      configMap:
        name: demo-config
"""

REPORT = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: report-config
data:
  TIME_ZONE: Europe/Stockholm
---
apiVersion: v1
kind: Pod
metadata:
  name: report
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      env:
        - name: TZ
          valueFrom:
            configMapKeyRef:
              name: report-config
              key: TIMEZONE
EOF
"""

CONFIG_YAML = """
apiVersion: v1
kind: ConfigMap
metadata:
  name: app-config
data:
  GREETING: hello
  COLOR: blue
"""

APP_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: app
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      envFrom:
        - configMapRef:
            name: app-config
      env:
        - name: PASSWORD
          valueFrom:
            secretKeyRef:
              name: app-secret
              key: PASSWORD
      volumeMounts:
        - name: config
          mountPath: /etc/app
  volumes:
    - name: config
      configMap:
        name: app-config
"""


def decode(secret, key):
    raw = dig(secret, f"data.{key}")
    return base64.b64decode(raw).decode() if raw else None


def check_configmap(k):
    cm = require(k, "configmap", "app-config")
    require_applied(cm, "config.yaml")
    data = cm.get("data") or {}
    for key, want in (("GREETING", "hello"), ("COLOR", "blue")):
        if key not in data:
            fail(f"ConfigMap `app-config` has no key `{key}`. Keys found: {', '.join(data) or 'none'}.")
        if data[key] != want:
            fail(f"ConfigMap key `{key}` is `{data[key]}`; it should be `{want}`.")
    return "ConfigMap `app-config` holds GREETING and COLOR."


def check_secret(k):
    s = require(k, "secret", "app-secret")
    val = decode(s, "PASSWORD")
    if val is None:
        fail(f"Secret `app-secret` has no key `PASSWORD`. Keys found: {', '.join(s.get('data') or {}) or 'none'}.")
    if val != "s3cr3t":
        fail(f"Secret key `PASSWORD` decodes to `{val}`; it should be `s3cr3t` (no trailing newline).")
    return "Secret `app-secret` holds PASSWORD."


def db_password(k):
    s = k.get("secret", "db-credentials")
    return [decode(s, "password")] if s else []


def check_token(k):
    pod = require(k, "pod", "demo")
    require_applied(pod, "demo.yaml")
    require_pod_ready(k, "demo")
    if decode(require(k, "secret", "demo-secret"), "TOKEN") != "abc123":
        fail("The Secret `demo-secret` should still have the key `TOKEN` with the value `abc123`. Other apps use it.")
    env = dig(pod, "spec.containers.0.env", [])
    if not any(dig(e, "valueFrom.secretKeyRef.name") == "demo-secret" and dig(e, "valueFrom.secretKeyRef.key") == "TOKEN" for e in env):
        fail("The Pod should still take the token from the key `TOKEN` in the Secret `demo-secret`. Only its name inside the container changes.")
    _, value = k.exec("demo", "printenv", "AUTH_TOKEN")
    if value.strip() != "abc123":
        fail("The container has no variable `AUTH_TOKEN` with the value `abc123`. If you have changed the file, has the Pod been created again since?")
    return "The Secret says `TOKEN`, the program sees `AUTH_TOKEN`, and the Pod's manifest connects the two."


def check_app(k):
    require(k, "pod", "app")
    require_pod_ready(k, "app")
    rc, env = k.exec("app", "env")
    if rc != 0:
        fail(f"Could not run `env` in Pod `app`: {env[:200]}")
    env = dict(line.split("=", 1) for line in env.splitlines() if "=" in line)
    if env.get("GREETING") != "hello":
        fail("Inside the Pod, `GREETING` is not `hello`. Does the container take every key of `app-config` with `envFrom`?")
    if env.get("PASSWORD") != "s3cr3t":
        fail("Inside the Pod, `PASSWORD` is not `s3cr3t`. Look at how `demo` gets its token.")
    rc, color = k.exec("app", "cat", "/etc/app/COLOR")
    if rc != 0:
        fail("`/etc/app/COLOR` does not exist in the Pod. It takes a volume in the Pod's `spec` and a `volumeMounts` entry in the container, with the same name.")
    return "The Pod sees GREETING and PASSWORD as env vars, and COLOR as a file."


def check_update(k):
    cm = require(k, "configmap", "app-config")
    color = (cm.get("data") or {}).get("COLOR")
    if color != "green":
        fail(f"`COLOR` in ConfigMap `app-config` is `{color}`; change it to `green`.")
    return "ConfigMap updated. Now let's see what the Pod noticed."


def check_report(k):
    require(k, "configmap", "report-config")
    require_pod_ready(k, "report")
    rc, tz = k.exec("report", "printenv", "TZ")
    if rc != 0 or "Stockholm" not in tz:
        fail(f"The container's `TZ` is `{tz}`; it should be `Europe/Stockholm`.")
    return "The Pod found the key, and `TZ` is set."


LESSON = Lesson(
    title="ConfigMaps and Secrets",
    summary="configuration outside the image",
    namespace="config",
    revision=2,
    setup=SETUP,
    files={"demo.yaml": DEMO_YAML},
    steps=[
        Page(
            title="Configuration is data, not image",
            text="""
            The same image should run in test and production. What differs (settings,
            hostnames, passwords) lives in two kinds of API objects:

            - **ConfigMap**: plain key/value data, such as settings or whole config files.
            - **Secret**: the same idea, for credentials. Values are stored base64-encoded,
              and access can be restricted separately with RBAC (lesson @n:rbac@).

            A Pod consumes them in two ways:

            - as **environment variables**, set once when the container starts;
            - as **files** in a mounted volume: each key becomes a file. Think of it as
              the kubelet dropping files into a directory under `/etc` for you.

            ```diagram
             ConfigMap                    Pod
             ┌──────────────────┐  env    ┌───────────────────────┐
             │ LANGUAGE: sv     │────────▶│ $LANGUAGE             │
             │ motd: Welcome... │────────▶│ /etc/demo/motd        │
             └──────────────────┘ volume  │                       │
             Secret                       │                       │
             ┌──────────────────┐  env    │                       │
             │ TOKEN: (hidden)  │────────▶│ $API_TOKEN            │
             └──────────────────┘         └───────────────────────┘
            ```

            Next you read a manifest that does all of this, and then you run it.
            """,
        ),
        Page(
            title="Read the manifest",
            text="""
            The tutor has put a file `demo.yaml` in your directory. It isn't applied yet. It
            describes three objects: a ConfigMap, a Secret, and a Pod that uses them. Read it:

            ```
            !cat demo.yaml
            ```

            This is the part of the Pod that connects it to the other two. There are three
            ways, and you can use any one of them on its own:

            ```
            spec:
              containers:
                - name: app
                  image: busybox:1.37
                  envFrom:                   # 1. every key becomes a variable
                    - configMapRef:
                        name: demo-config
                  env:                       # 2. one key, with a name you choose
                    - name: API_TOKEN
                      valueFrom:
                        secretKeyRef:
                          name: demo-secret
                          key: TOKEN
                  volumeMounts:              # 3b. where in the container
                    - name: config
                      mountPath: /etc/demo
              volumes:                       # 3a. what to mount
                - name: config
                  configMap:
                    name: demo-config
            ```

            - In way 2 there are two names. `key: TOKEN` says which entry of the Secret to
              take. `name: API_TOKEN` says what the variable is called in the container.
            - A **volume** always has two halves. `volumes` belongs to the Pod and says what
              it is; `volumeMounts` belongs to a container and says where it goes. The name
              (`config` here) only ties the two together.
            - ConfigMap and Secret work the same way in all three. Only the words differ:
              `configMapRef` or `secretRef`, `configMapKeyRef` or `secretKeyRef`.

            You don't have to remember this. Come back to this page, or use
            `kubectl explain pod.spec.containers.env.valueFrom`.
            """,
        ),
        Task(
            title="Follow a value into the Pod",
            text="""
            Apply `demo.yaml`, and find each value from the file inside the container:

            ```
            kubectl apply -f demo.yaml
            kubectl exec demo -- env
            kubectl exec demo -- cat /etc/demo/motd
            ```

            Now a common problem. The program in the container is replaced by one that reads
            its token from the variable `AUTH_TOKEN`. You can't change the program. You can't
            rename the key in the Secret either, because other apps use it.

            Change `demo.yaml` so that the container gets the token as `AUTH_TOKEN`, and make
            it take effect. The variables of an existing Pod can't be changed, so delete the
            Pod before you apply the file again.
            """,
            check=check_token,
            solution="sed -i 's/API_TOKEN/AUTH_TOKEN/' demo.yaml\nkubectl delete pod demo --ignore-not-found --grace-period=1\nkubectl apply -f demo.yaml\nkubectl wait --for=condition=Ready pod/demo --timeout=120s",
            hints=[
                "Way 2 on the previous page has two names. Which one is the program's, and which one is the Secret's?",
                "`kubectl delete pod demo`, then `kubectl apply -f demo.yaml`.",
                "`kubectl exec demo -- env | grep abc123` shows under which name the value arrives.",
            ],
        ),
        Task(
            title="Write a ConfigMap",
            text="""
            Write `config.yaml`: a ConfigMap named `app-config` with the key `GREETING` set
            to `hello` and the key `COLOR` set to `blue`. Apply it.

            It is the shortest manifest you will ever write. A ConfigMap has no `spec`,
            because there is nothing for a controller to do. Look at `demo-config` for its
            shape.
            """,
            check=check_configmap,
            solution=write_file("config.yaml", CONFIG_YAML) + "kubectl apply -f config.yaml",
            hints=[
                "`kubectl get configmap demo-config -o yaml`: which field holds the keys?",
                "`apiVersion: v1`, `kind: ConfigMap`, `metadata` with the name, and `data` with the two keys.",
                "Let kubectl write it for you: `kubectl create configmap app-config --from-literal=GREETING=hello --from-literal=COLOR=blue --dry-run=client -o yaml`. `--dry-run=client -o yaml` prints the manifest instead of creating anything.",
            ],
        ),
        Task(
            title="Create a Secret",
            text="""
            Create a Secret `app-secret` with key `PASSWORD` and value `s3cr3t`:

            ```
            kubectl create secret generic app-secret --from-literal=PASSWORD=s3cr3t
            kubectl get secret app-secret -o yaml
            ```

            This time without a file, on purpose: manifests end up in git, and a password
            shouldn't. (`generic` is the type for arbitrary keys. Others exist for TLS
            certificates and registry credentials.)
            """,
            check=check_secret,
            solution="kubectl create secret generic app-secret --from-literal=PASSWORD=s3cr3t",
            hints=["`kubectl create secret generic app-secret --from-literal=PASSWORD=s3cr3t`"],
        ),
        Quiz(
            title="base64 is not encryption",
            text="""
            The tutor created another Secret, `db-credentials`. Read its password. No
            special permission or key is needed beyond being allowed to `get` the Secret:

            ```
            kubectl get secret db-credentials -o jsonpath='{.data.password}' | base64 -d; echo
            ```

            What is the password?
            """,
            answers=db_password,
            hints=["Run the command above. `base64 -d` decodes."],
            explain="""
            Anyone who can read a Secret can read its value. Protect Secrets with RBAC,
            enable encryption at rest in etcd, and never commit them to git in plain form.
            For GitOps, tools such as Sealed Secrets, SOPS or External Secrets keep only
            encrypted data or references in the repository.
            """,
        ),
        Task(
            title="Use both in a Pod",
            text="""
            Write `app.yaml`: a Pod named `app` with one `busybox:1.37` container that runs
            `sleep infinity`. Inside the container:

            - every key of `app-config` is an environment variable;
            - `PASSWORD` is an environment variable, taken from the Secret `app-secret`;
            - the keys of `app-config` are also files in `/etc/app`.

            Apply it, and look inside:

            ```
            kubectl exec app -- env
            kubectl exec app -- cat /etc/app/COLOR
            ```
            """,
            check=check_app,
            solution=write_file("app.yaml", APP_YAML) + "kubectl apply -f app.yaml\nkubectl wait --for=condition=Ready pod/app --timeout=90s",
            hints=[
                "The three requirements are the three ways on the page \"Read the manifest\", in the same order.",
                "Build it up: get the Pod running with `envFrom` only, then add the next part. A Pod can't be changed much after creation, so delete it (`kubectl delete pod app`) before you apply again.",
                "`CreateContainerConfigError` means that it names something that doesn't exist. `kubectl describe pod app` says what.",
            ],
        ),
        Quiz(
            title="Predict: a changed ConfigMap",
            text="""
            Before the next step: the Pod `app` reads `COLOR` both as an environment
            variable and as a mounted file. You will change `COLOR` in the ConfigMap.
            Which will show the new value without restarting the Pod: the variable, the
            file, or both?
            """,
            answers=["file", "the file", "mounted file", "the mounted file", "volume", "the volume"],
            explain="""
            Only the file. A process's environment is fixed when it starts; the kubelet
            refreshes mounted files. Check it in the next step; it can take up to a
            minute.
            """,
        ),
        Task(
            title="Change the configuration",
            text="""
            Change `COLOR` in the ConfigMap to `green`. Any of these works:

            ```
            kubectl edit configmap app-config
            kubectl patch configmap app-config -p '{"data":{"COLOR":"green"}}'
            ```

            Then look inside the Pod again over the next minute:

            ```
            kubectl exec app -- sh -c 'echo "env: $COLOR"; echo "file: $(cat /etc/app/COLOR)"'
            ```
            """,
            check=check_update,
            solution="""kubectl patch configmap app-config -p '{"data":{"COLOR":"green"}}'""",
            hints=["`kubectl patch configmap app-config -p '{\"data\":{\"COLOR\":\"green\"}}'`"],
        ),
        Quiz(
            title="What did the environment variable do?",
            text="""
            ```
            kubectl exec app -- printenv COLOR
            ```

            What does `$COLOR` contain inside the running container now?
            """,
            answers=["blue"],
            hints=["Environment variables are set when a process starts."],
            explain="""
            Like any Linux process, a container's environment is fixed at `execve()`. To
            pick up new values the container must restart. For a Deployment, run
            `kubectl rollout restart deployment/<name>`. A bare Pod has to be deleted and
            created again.
            """,
        ),
        Quiz(
            title="What did the mounted file do?",
            text="""
            ```
            kubectl exec app -- cat /etc/app/COLOR
            ```

            What does the file contain now? (The kubelet syncs mounted ConfigMaps
            periodically: give it up to a minute or so.)
            """,
            answers=["green"],
            hints=["Run the command again after a few seconds."],
            explain="""
            Mounted ConfigMaps and Secrets update in place: the kubelet writes the new
            data and atomically swaps a symlink (`ls -la /etc/app` shows the `..data`
            link). The application still has to notice and re-read the file, the same
            problem as `systemctl reload`. One exception: a volume mounted with `subPath`
            never updates.
            """,
        ),
        Quiz(
            title="A Pod that won't start",
            setup=REPORT,
            text="""
            A new Pod, `report`, doesn't start. Its ConfigMap `report-config` exists, so
            what is missing? Find out what the kubelet is looking for.

            Answer with the name of the key it cannot find.
            """,
            answers=["TIMEZONE"],
            hints=[
                "Start with `kubectl get pods`, then look at the Events of the Pod.",
                "The message says `couldn't find key ...`.",
            ],
            explain="""
            The Pod asks for `TIMEZONE`. Compare that with what the ConfigMap contains:
            `kubectl get configmap report-config -o yaml`.
            """,
        ),
        Task(
            title="Get it running",
            text="""
            Make Pod `report` start, with its variable `TZ` set to `Europe/Stockholm`. The
            Pod and the ConfigMap disagree about a name, so either side can change.
            """,
            check=check_report,
            solution="""kubectl patch configmap report-config -p '{"data":{"TIMEZONE":"Europe/Stockholm"}}'
kubectl wait --for=condition=Ready pod/report --timeout=120s""",
            hints=[
                "The ConfigMap is easier to change than the Pod: `kubectl edit configmap report-config`.",
                "You don't have to restart anything. The kubelet tries again by itself, within a minute or so.",
            ],
            timeout=150,
        ),
        Page(
            title="How this connects",
            text="""
            ConfigMaps and Secrets are the plainest **refers to** link:

            ```diagram
             Pod app ──refers to──▶ ConfigMap app-config   (env or volume)
                     ──refers to──▶ Secret    app-secret
            ```

            The API server does not check that the target exists when the Pod is
            created; the kubelet resolves the name when it starts the container. That
            is the `CreateContainerConfigError` from lesson @n:bigpicture@. Environment variables
            are read once, at container start. Files from a volume are refreshed by
            the kubelet while the Pod runs.

            A Secret is a ConfigMap with a separate permission (lesson @n:rbac@), not with
            encryption: base64 is an encoding.
            """,
        ),
        Quiz(
            title="Recall: which link",
            text="""
            Which kind of link connects a Pod to a ConfigMap: owns, selects or refers
            to?
            """,
            answers=["refers to", "refers", "refer", "refers to (name)", "reference", "by name"],
            explain="""
            Refers to: the Pod names the ConfigMap. Nothing is selected and nothing is
            owned.
            """,
        ),
        Quiz(
            title="Recall: who reads it",
            text="""
            Which component reads the ConfigMap and puts its values into the
            container, as variables at start and as files while it runs?
            """,
            answers=["kubelet", "the kubelet"],
            explain="""
            The kubelet on the Pod's node. The API server only stores the ConfigMap;
            if the kubelet cannot find it, the container does not start.
            """,
        ),
    ],
)
