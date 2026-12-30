from textwrap import indent

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, pod_ready, pods_for, require
from k8stutor.shop import (
    API_SECRET, API_YAML_3, CONFIG_YAML, PART_1, PART_2, WEB_YAML_3, break_shop, explain_fault, fault_answer, probes_yaml,
    require_address, require_probes, require_tier, write_file,
)

FAULTS = ("config", "probe", "selector", "port", "pods")
NEED = "deployment/web deployment/api service/web service/api configmap/shop-page configmap/api-config secret/api-secret"

ROLLOUT = "kubectl rollout status deployment/web --timeout=120s\nkubectl rollout status deployment/api --timeout=120s\n"


def without_probes(manifest: str) -> str:
    """The solutions of the first steps, which should not give away the later one."""
    return manifest.replace(indent(probes_yaml().lstrip("\n"), " " * 10), "")


def api_env(k) -> list[dict]:
    """The environment of every api Pod."""
    envs = []
    for p in pods_for(k, "app=shop,tier=api"):
        if pod_ready(p):
            _, out = k.exec(p["metadata"]["name"], "env")
            envs.append(dict(line.split("=", 1) for line in out.splitlines() if "=" in line))
    return envs


def check_page(k):
    cm = require(k, "configmap", "shop-page")
    if "index.html" not in (cm.get("data") or {}):
        fail(f"ConfigMap `shop-page` has the keys {list(cm.get('data') or {})}. The key becomes the file name, so it should be `index.html`.")
    require_tier(k, "web", "web.yaml", 4)
    page = require_address(k, "web", "web-service.yaml", 80)
    if "Welcome to the shop" not in page:
        fail(f"`http://web` answers, but not with your page: `{page[:80]}`")
    return "`http://web` shows your page, and the image is unchanged."


def check_settings(k):
    cm = require(k, "configmap", "api-config").get("data") or {}
    for key in ("CURRENCY", "LOG_LEVEL"):
        if key not in cm:
            fail(f"ConfigMap `api-config` has no key `{key}`.")
    require(k, "secret", "api-secret")
    if "API_KEY" in cm:
        fail("`API_KEY` is in the ConfigMap. It is a credential, so keep it only in the Secret.")
    require_tier(k, "api", "api.yaml", 2)
    for env in api_env(k):
        for key in ("CURRENCY", "LOG_LEVEL", "API_KEY"):
            if not env.get(key):
                fail(f"An api Pod has no environment variable `{key}`.")
    require_address(k, "api", "api.yaml", 8080)
    return "Every api Pod gets its settings from `api-config` and its key from `api-secret`."


def check_probes(k):
    require_probes(require(k, "deployment", "web"))
    require_probes(require(k, "deployment", "api"))
    check_page(k)
    check_settings(k)
    return "Both apps now tell Kubernetes when they can take traffic."


def check_currency(k):
    value = dig(require(k, "configmap", "api-config"), "data.CURRENCY")
    if value != "EUR":
        fail(f"`CURRENCY` in ConfigMap `api-config` is `{value}`; it should be `EUR`.")
    check_settings(k)
    old = [e.get("CURRENCY") for e in api_env(k) if e.get("CURRENCY") != "EUR"]
    if old:
        fail(f"The ConfigMap is right, but {len(old)} running api Pods still have `CURRENCY={old[0]}`.")
    return "All api Pods run with the new currency."


def check_repaired(k):
    check_probes(k)
    return "The shop works again. " + explain_fault(k)


WORDS = """
            - `config`: a Pod needs a ConfigMap that isn't there
            - `probe`: the readiness probe asks for the wrong thing
            - `selector`: a Service looks for the wrong Pods
            - `port`: a Service sends traffic to a port where nothing listens
            - `pods`: a Deployment has no Pods
"""

LESSON = Lesson(
    title="The shop, part 3: settings and health",
    summary="configuration, probes, and five kinds of fault",
    namespace="shop",
    workdir="shop",
    setup=PART_1 + PART_2,
    steps=[
        Page(
            title="What the shop needs next",
            text="""
            The shop still shows nginx's own welcome page, and the api has no settings. You
            could build new images for that, but then every change of text or price needs a
            new image. In this part, everything that may change moves out of the image:

            ```diagram
             ConfigMap shop-page  ──file──▶ web Pods    serves your page
             ConfigMap api-config ──env───▶ api Pods    CURRENCY, LOG_LEVEL
             Secret    api-secret ──env───▶ api Pods    API_KEY
            ```

            Then both apps get probes, so that Kubernetes knows when they work. At the end
            something breaks, and now there are five kinds of fault to choose from.

            You change `web.yaml` and `api.yaml` from the earlier parts, in the same
            directory. Keep using the `client` Pod to test, or create it again:

            ```
            kubectl run client --image=busybox:1.37 -- sleep infinity
            ```
            """,
        ),
        Task(
            title="Goal: your own page",
            text="""
            Make `http://web` answer with a page that says `Welcome to the shop`, without
            changing the image:

            - Put the page in a ConfigMap `shop-page`, in a new file `config.yaml`.
            - nginx serves the files in `/usr/share/nginx/html`.

            Test it from your `client` Pod.
            """,
            check=check_page,
            solution=write_file("config.yaml", CONFIG_YAML) + write_file("web.yaml", without_probes(WEB_YAML_3))
            + "kubectl apply -f config.yaml -f web.yaml\nkubectl rollout status deployment/web --timeout=120s",
            hints=[
                "In a mounted ConfigMap, each key becomes a file. Which file name does a web server look for first?",
                "The Pod needs a volume, and the container a `volumeMounts` entry. In a Deployment, both go under `spec.template.spec`.",
                "A text over several lines is written as `index.html: |`, with the text indented below it.",
            ],
        ),
        Task(
            title="Goal: settings for the api",
            text="""
            Give the api Pods three environment variables:

            - `CURRENCY=SEK` and `LOG_LEVEL=info`, from a ConfigMap `api-config`. Add it to
              `config.yaml`.
            - `API_KEY`, from a Secret `api-secret`. Choose the value yourself, and keep it
              out of your files.

            Check with `kubectl exec deploy/api -- env`.
            """,
            check=check_settings,
            solution=API_SECRET + "\n" + write_file("api.yaml", without_probes(API_YAML_3))
            + "kubectl apply -f config.yaml -f api.yaml\nkubectl rollout status deployment/api --timeout=120s",
            hints=[
                "`---` on a line of its own separates two objects in one file.",
                "Lesson @n:config@ has a page called \"Read the manifest\" with all three ways to do it.",
                "`kubectl create secret generic api-secret --from-literal=API_KEY=<something>`",
            ],
        ),
        Task(
            title="Goal: only healthy Pods get traffic",
            text="""
            Add probes to **both** apps:

            - A Pod gets traffic only while it answers requests for `/`.
            - A container that no longer accepts connections is restarted.
            """,
            check=check_probes,
            solution=write_file("web.yaml", WEB_YAML_3) + write_file("api.yaml", API_YAML_3)
            + "kubectl apply -f web.yaml -f api.yaml\n" + ROLLOUT,
            hints=[
                "A readiness probe and a liveness probe, in each container.",
                "The api answers clients on port 8080, but the kubelet doesn't go through the Service. Which port does it need?",
            ],
        ),
        Quiz(
            title="Predict: a new currency",
            text="""
            You are about to change `CURRENCY` in `config.yaml` to `EUR` and apply that file,
            and nothing else. Will the running api Pods use the new value? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. They read it as an environment variable, which is fixed when the container
            starts. And the Deployment doesn't notice either: its Pod template still says
            the same thing, so there is nothing to roll out.
            """,
        ),
        Task(
            title="Goal: charge in euros",
            text="""
            Make every running api Pod use `CURRENCY=EUR`. The shop has to stay up while you
            do it, so don't delete all the Pods at once.
            """,
            check=check_currency,
            solution="sed -i 's/CURRENCY: SEK/CURRENCY: EUR/' config.yaml\nkubectl apply -f config.yaml\n"
            "kubectl rollout restart deployment/api\nkubectl rollout status deployment/api --timeout=120s",
            hints=[
                "The file first, then the Pods.",
                "`kubectl rollout` has a subcommand that replaces the Pods one by one without changing the manifest.",
            ],
        ),
        Quiz(
            title="Something is wrong",
            setup=break_shop(FAULTS, NEED),
            text=f"""
            Someone changed something in the shop. This time you don't even know whether
            customers notice: a rolling update keeps the old Pods until the new ones are
            Ready, so a fault can hide behind Pods that still work.

            Find out what is wrong, and answer with one word:
            {WORDS}
            """,
            answers=fault_answer,
            hints=[
                "Start wide: `kubectl get deployments,pods,endpointslices`. What isn't as it should be? You want 4 web Pods and 2 api Pods.",
                "A Pod that is new and not Ready: `kubectl describe pod <name>`, and read the Events.",
                "All Pods healthy: test both addresses from `client`, and compare the Service with its Pods, as in part 2.",
            ],
            explain="""
            Next, repair it.
            """,
        ),
        Task(
            title="Repair it",
            text="""
            Bring the shop back to what your files describe.
            """,
            check=check_repaired,
            solution="kubectl apply -f config.yaml -f web.yaml -f web-service.yaml -f api.yaml\n" + ROLLOUT,
            hints=[
                "`kubectl diff -f .` compares everything in the directory with the cluster.",
                "A Pod that waits for a ConfigMap starts by itself once the ConfigMap is there. It can take a minute.",
            ],
            timeout=180,
        ),
        Quiz(
            title="And again",
            setup=break_shop(FAULTS, NEED, again=True),
            text=f"""
            Another fault, of another kind. Try it without hints.
            {WORDS}
            """,
            answers=fault_answer,
            hints=[
                "Are all Pods there and Ready? If not, `kubectl describe` one of them. If so, test the addresses.",
            ],
            explain="""
            Repair it in the next step.
            """,
        ),
        Task(
            title="Repair it again",
            text="""
            Bring the shop back once more.
            """,
            check=check_repaired,
            solution="kubectl apply -f config.yaml -f web.yaml -f web-service.yaml -f api.yaml\n" + ROLLOUT,
            hints=["Apply the file that describes the broken object."],
            timeout=180,
        ),
        Page(
            title="How this connects",
            text="""
            Read the state of the Pods first. It tells you which half of the problem you
            are in:

            | What you see | Where to look |
            |---|---|
            | a new Pod that never starts | what it refers to: ConfigMap, Secret, image |
            | Running, but not Ready | its readiness probe, then its logs |
            | fewer Pods than you asked for | the Deployment |
            | all Pods Ready, address fails | the Service: `selector`, then `targetPort` |

            Two things you did here come back later. Changing a ConfigMap doesn't restart
            anything: lesson @n:kustomize@ shows a way to make it do so. And `api-secret`
            exists only in the cluster: your files can't rebuild it. That is a real problem
            for anyone who runs things from git.
            """,
        ),
        Quiz(
            title="Recall: new settings",
            text="""
            A Deployment reads its settings from a ConfigMap as environment variables. You
            changed the ConfigMap. Which `kubectl rollout` subcommand makes the Pods use it?
            """,
            answers=["restart", "rollout restart", "kubectl rollout restart"],
            explain="""
            `kubectl rollout restart deployment/<name>` replaces the Pods one by one, and
            the new ones read the new values.
            """,
        ),
        Quiz(
            title="Recall: Running but not Ready",
            text="""
            After a rollout, a new Pod stays `Running` with READY `0/1`, and the old Pods stay
            too. Which part of the container's spec do you check first?
            """,
            answers=["readinessProbe", "readiness probe", "the readiness probe", "the readinessProbe", "readiness"],
            explain="""
            The readiness probe. Until it passes, the rollout waits, so your customers still
            get the old version.
            """,
        ),
    ],
)
