import base64

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, require, require_pod_ready

APP_YAML = """
# A Pod that reads configuration three ways. Replace each TODO, then:
#   kubectl apply -f app.yaml
apiVersion: v1
kind: Pod
metadata:
  name: app
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sh", "-c", "sleep infinity"]
      envFrom:                    # every key of the ConfigMap becomes an env variable
        - configMapRef:
            name: TODO            # the ConfigMap's name
      env:
        - name: PASSWORD          # one env variable from one key of a Secret
          valueFrom:
            secretKeyRef:
              name: TODO          # the Secret's name
              key: PASSWORD
      volumeMounts:
        - name: config
          mountPath: /etc/app     # each key appears as a file in this directory
  volumes:
    - name: config
      configMap:
        name: TODO                # the ConfigMap's name
"""


def decode(secret, key):
    raw = dig(secret, f"data.{key}")
    return base64.b64decode(raw).decode() if raw else None


def check_configmap(k):
    cm = require(k, "configmap", "app-config")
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


def check_app(k):
    pod = require(k, "pod", "app")
    require_pod_ready(k, "app")
    rc, env = k.exec("app", "env")
    if rc != 0:
        fail(f"Could not run `env` in Pod `app`: {env[:200]}")
    env = dict(line.split("=", 1) for line in env.splitlines() if "=" in line)
    if env.get("GREETING") != "hello":
        fail("Inside the Pod, `GREETING` is not `hello`. Is `envFrom.configMapRef.name` set to `app-config`?")
    if env.get("PASSWORD") != "s3cr3t":
        fail("Inside the Pod, `PASSWORD` is not `s3cr3t`. Is `secretKeyRef.name` set to `app-secret`?")
    rc, color = k.exec("app", "cat", "/etc/app/COLOR")
    if rc != 0:
        fail("`/etc/app/COLOR` does not exist in the Pod. Is the `configMap` volume's name set to `app-config`?")
    return "The Pod sees GREETING and PASSWORD as env vars, and COLOR as a file."


def check_update(k):
    cm = require(k, "configmap", "app-config")
    color = (cm.get("data") or {}).get("COLOR")
    if color != "green":
        fail(f"`COLOR` in ConfigMap `app-config` is `{color}`; change it to `green`.")
    return "ConfigMap updated. Now let's see what the Pod noticed."


LESSON = Lesson(
    title="ConfigMaps and Secrets",
    summary="configuration outside the image",
    namespace="config",
    files={"app.yaml": APP_YAML},
    setup="kubectl create secret generic db-credentials --from-literal=username=admin --from-literal=password=hunter2-k8s >/dev/null",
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
              the kubelet dropping files into `/etc/app/` for you.

            ```diagram
             ConfigMap app-config               Pod app
             ┌────────────────────┐ envFrom   ┌──────────────────────┐
             │ GREETING: hello    │──────────▶│ $GREETING  $COLOR    │
             │ COLOR:    blue     │──┐        │ (fixed at start)     │
             └────────────────────┘  │ volume │                      │
                                     └───────▶│ /etc/app/GREETING    │
             Secret app-secret                │ /etc/app/COLOR       │
             ┌────────────────────┐           │ (kubelet updates)    │
             │ PASSWORD: czNjcjN0 │──────────▶│ $PASSWORD            │
             └────────────────────┘  env      └──────────────────────┘
                      (base64 of s3cr3t)
            ```
            """,
        ),
        Task(
            title="Create a ConfigMap",
            text="""
            Create a ConfigMap `app-config` with two keys: `GREETING=hello` and
            `COLOR=blue`.

            ```
            kubectl create configmap app-config --from-literal=GREETING=hello --from-literal=COLOR=blue
            kubectl get configmap app-config -o yaml
            ```

            `--from-file=nginx.conf` would turn a whole file into one key, which is how
            you ship real configuration files.
            """,
            check=check_configmap,
            solution="kubectl create configmap app-config --from-literal=GREETING=hello --from-literal=COLOR=blue",
            hints=["`kubectl create configmap app-config --from-literal=GREETING=hello --from-literal=COLOR=blue`"],
        ),
        Task(
            title="Create a Secret",
            text="""
            Create a Secret `app-secret` with key `PASSWORD` and value `s3cr3t`:

            ```
            kubectl create secret generic app-secret --from-literal=PASSWORD=s3cr3t
            kubectl get secret app-secret -o yaml
            ```

            `generic` is the type for arbitrary keys. Others exist for TLS certificates
            (`tls`) and registry credentials (`docker-registry`).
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
            `app.yaml` in your workspace defines a Pod that takes the ConfigMap `app-config`
            as env variables, the key `PASSWORD` of your Secret `app-secret` (not the tutor's
            `db-credentials`) as an env variable, and the ConfigMap again as files under
            `/etc/app`. Replace the three TODOs and apply it:

            ```
            !${EDITOR:-vi} app.yaml
            kubectl apply -f app.yaml
            kubectl exec app -- env
            kubectl exec app -- ls -l /etc/app
            kubectl exec app -- cat /etc/app/COLOR
            ```

            If the Pod hangs in `CreateContainerConfigError`, it references something that
            does not exist. `kubectl describe pod app` says what.
            """,
            check=check_app,
            solution="""
sed -i 's/name: TODO .*ConfigMap.*/name: app-config/; s/name: TODO .*Secret.*/name: app-secret/' app.yaml
kubectl apply -f app.yaml
kubectl wait --for=condition=Ready pod/app --timeout=90s
""",
            hints=[
                "Two TODOs are `app-config`, and one is `app-secret`.",
                "Pod specs are mostly immutable. After a mistake: `kubectl delete pod app`, fix the file, then apply again.",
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
