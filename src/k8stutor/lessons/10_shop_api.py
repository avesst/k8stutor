from k8stutor.kube import KubeError, dig
from k8stutor.lesson import Lesson, Page, Quiz, Task
from k8stutor.shop import WEB_YAML, require_address, require_tier, write_file

WEB_SERVICE = """
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector:
    app: shop
    tier: web
  ports:
    - port: 80
      targetPort: 80
"""

API_YAML = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: shop
      tier: api
  template:
    metadata:
      labels:
        app: shop
        tier: api
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports:
            - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: api
spec:
  selector:
    app: shop
    tier: api
  ports:
    - port: 8080
      targetPort: 80
"""

# The web front from part 1 may be gone (a reset, a new cluster) or skipped.
SETUP = f"""
if ! kubectl get deployment web >/dev/null 2>&1; then
  [ -e web.yaml ] || {write_file("web.yaml", WEB_YAML)}
  kubectl apply -f web.yaml || true
fi
"""

FAULTS = ("selector", "port", "pods")
TIERS = ("web", "api")
FAULT_KEY = "k8stutor/fault"


def break_shop(again: bool = False) -> str:
    """Bash that breaks one tier in one way and records "<fault> <tier>" on the namespace."""
    pick = "fault=$((RANDOM % 3))"
    if again:
        # A different kind of fault than last time.
        pick = f"""
last=$(kubectl get namespace shop -o jsonpath='{{.metadata.annotations.k8stutor/fault}}')
case "$last" in {FAULTS[0]}*) last=0;; {FAULTS[1]}*) last=1;; *) last=2;; esac
fault=$(( (last + 1 + RANDOM % 2) % 3 ))
"""
    return f"""
for o in deployment/web deployment/api service/web service/api; do
  kubectl get "$o" >/dev/null 2>&1 || {{ echo "$o does not exist yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }}
done
{pick}
tiers=({' '.join(TIERS)}); tier=${{tiers[$((RANDOM % 2))]}}
names=({' '.join(FAULTS)}); name=${{names[$fault]}}
# apply only repairs fields the learner's file sets, and web-service.yaml may omit targetPort.
if [ "$name" = port ]; then tier=api; fi
case $name in
  selector) kubectl patch service "$tier" --type=merge -p '{{"spec":{{"selector":{{"tier":"'"$tier"'-v2"}}}}}}';;
  port) kubectl patch service "$tier" --type=json -p '[{{"op":"add","path":"/spec/ports/0/targetPort","value":8000}}]';;
  pods) kubectl scale "deployment/$tier" --replicas=0
        kubectl wait --for=delete pod -l "app=shop,tier=$tier" --timeout=60s;;
esac
kubectl annotate namespace shop "{FAULT_KEY}=$name $tier" --overwrite
"""


def current_fault(k) -> tuple[str, str]:
    ns = k.get("namespace", "shop", ns=None)
    value = (dig(ns, "metadata.annotations", {}) if ns else {}).get(FAULT_KEY)
    if not value:
        raise KubeError("The tutor has not broken the shop yet. Finish the earlier steps, then open this step again.")
    fault, tier = value.split()
    return fault, tier


def fault_answer(k):
    return [current_fault(k)[0]]


EXPLAINED = {
    "selector": "The selector of Service `{0}` matched no Pods. The sign: healthy Pods, but no endpoints.",
    "port": "Service `{0}` sent traffic to port 8000, where nothing listens. The sign: endpoints exist, but the connection is refused.",
    "pods": "Deployment `{0}` was scaled to 0. The sign: no endpoints, and no Pods with the right labels either.",
}


def check_web_address(k):
    require_tier(k, "web", "web.yaml", 4)
    require_address(k, "web", "web-service.yaml", 80)
    return "`http://web` answers, and only web Pods are behind it."


def check_api(k):
    require_tier(k, "api", "api.yaml", 2)
    require_address(k, "api", "api.yaml", 8080)
    require_address(k, "web", "web-service.yaml", 80)
    return "`http://api:8080` answers, and `http://web` still reaches only the web Pods."


def check_repaired(k):
    fault, tier = current_fault(k)
    check_web_address(k)
    check_api(k)
    return "The shop works again. " + EXPLAINED[fault].format(tier)


ORDER = """
            ```diagram
             name ──▶ Service ──selector──▶ endpoints ──targetPort──▶ container
            ```
"""

LESSON = Lesson(
    title="The shop, part 2: finding each other",
    summary="stable addresses, a second app, and faults",
    namespace="shop",
    workdir="shop",
    setup=SETUP,
    steps=[
        Page(
            title="What the shop needs next",
            text="""
            Your web front runs, but nothing can find it: its Pods have IP addresses that
            change. In this part you give it a stable address, and add a second app that
            the web front could call.

            ```diagram
             client ──▶ http://web ───────▶ 4 web Pods   app=shop, tier=web
                    ──▶ http://api:8080 ──▶ 2 api Pods   app=shop, tier=api
            ```

            As in part 1, you get goals and write the files yourself, in the same `shop`
            directory. Then the shop breaks, and you are not told how.

            You need somewhere to test from. This Pod stays around, so you can run commands
            in it as often as you like:

            ```
            kubectl run client --image=busybox:1.37 -- sleep infinity
            kubectl exec client -- wget -qO- -T 3 http://web
            ```

            (The second command fails until you have done the next step.)
            """,
        ),
        Task(
            title="Goal: an address for the web front",
            text="""
            Write `web-service.yaml` and apply it:

            - Other Pods reach the web front at `http://web`.
            - The address never sends traffic to anything but the web Pods. Soon there will
              be other Pods with the label `app=shop`.

            Test it from your `client` Pod.
            """,
            check=check_web_address,
            solution=write_file("web-service.yaml", WEB_SERVICE) + "kubectl apply -f web-service.yaml",
            hints=[
                "The name in the address is the name of the Service.",
                "`http://` without a port means port 80.",
                "Which label do the web Pods have that the other shop Pods won't have? A selector can list several labels, and a Pod must match all of them.",
            ],
        ),
        Task(
            title="Goal: a second app",
            text="""
            Write `api.yaml` with everything the api needs, and apply it:

            - 2 copies of `nginx:1.27-alpine` that are replaced if they die, labelled
              `app=shop` and `tier=api`. (nginx stands in for a real api here.)
            - Other Pods reach it at `http://api:8080`. nginx itself still listens on
              port 80.

            That takes two objects. One file can hold several: put a line with only `---`
            between them.
            """,
            check=check_api,
            solution=write_file("api.yaml", API_YAML) + "kubectl apply -f api.yaml\nkubectl rollout status deployment/api --timeout=120s",
            hints=[
                "You need a Deployment and a Service, both named `api`.",
                "The Deployment is close to your `web.yaml`. Which values differ?",
                "A Service port has two numbers: the one clients use, and the one the container listens on. `kubectl explain service.spec.ports` tells you which is which.",
            ],
        ),
        Quiz(
            title="The shop doesn't work",
            setup=break_shop(),
            text=f"""
            Someone changed something, and customers say the shop doesn't work. That is all
            you know. Either `web` or `api` could be affected.
            {ORDER}
            Find out where the request stops, and answer with one word:

            - `selector`: the Service looks for the wrong Pods
            - `port`: the Service finds its Pods, but traffic goes to a port where nothing
              listens
            - `pods`: there are no Pods to find
            """,
            answers=fault_answer,
            hints=[
                "First find out which address fails: try `http://web` and `http://api:8080` from your `client` Pod.",
                "`kubectl get endpointslices`: does the broken Service have endpoints?",
                "No endpoints: compare `kubectl describe service <name>` with `kubectl get pods --show-labels`. Endpoints, but no answer: look at the port in the endpoint slice.",
            ],
            explain="""
            Next, repair it.
            """,
        ),
        Task(
            title="Repair it",
            text="""
            Make both addresses work again. Your files still describe how the shop should
            be, so the shortest way is to apply the right one.
            """,
            check=check_repaired,
            solution="kubectl apply -f web.yaml -f web-service.yaml -f api.yaml\nkubectl rollout status deployment/web --timeout=120s\nkubectl rollout status deployment/api --timeout=120s",
            hints=[
                "`kubectl diff -f <file>` shows what differs from your file.",
                "`kubectl apply -f <file>`",
            ],
        ),
        Quiz(
            title="And again",
            setup=break_shop(again=True),
            text=f"""
            The shop is broken again, in a different way this time. Try it without hints.
            {ORDER}
            Where does the request stop: `selector`, `port` or `pods`?
            """,
            answers=fault_answer,
            hints=[
                "Work from left to right: which address fails, does it have endpoints, and does something listen on that port?",
            ],
            explain="""
            Repair it in the next step.
            """,
        ),
        Task(
            title="Repair it again",
            text="""
            Make both addresses work again.
            """,
            check=check_repaired,
            solution="kubectl apply -f web.yaml -f web-service.yaml -f api.yaml\nkubectl rollout status deployment/web --timeout=120s\nkubectl rollout status deployment/api --timeout=120s",
            hints=["Apply the file that describes the broken object."],
        ),
        Page(
            title="How this connects",
            text="""
            All three faults look the same to a customer. Two questions tell them apart:

            | Endpoints? | Pods with the right labels? | Look at |
            |---|---|---|
            | none | yes | the Service's `selector` |
            | none | no | the Deployment |
            | yes | yes | the Service's `targetPort` |

            The Pods can be perfectly healthy in all of these except the second. That is
            why `kubectl get pods` alone doesn't tell you whether an application works.

            Your directory now describes the whole shop. `kubectl apply -f .` in it would
            rebuild everything in an empty cluster.
            """,
        ),
        Quiz(
            title="Recall: refused",
            text="""
            Clients connect to `http://api:8080`, and the program in the Pods listens on
            port 80. The Pods are Ready and the Service has endpoints, but every connection
            is refused. This is the `ports` part of the Service:

            ```
            ports:
              - port: 8080
                targetPort: 8000
            ```

            Which of the two has the wrong value: `port` or `targetPort`?
            """,
            answers=["targetPort", "target port", "spec.ports.targetPort", "ports.targetPort", "the targetPort"],
            hints=["Follow one request: which number does the client use, and which number does the Service use to reach the Pod?"],
            explain="""
            `targetPort`: it has to be the port the program listens on, so 80. `port` is
            right, because it is the one clients use. If `port` were wrong, clients would
            ask for a port the Service doesn't have, and no request would reach a Pod.
            """,
        ),
        Quiz(
            title="Recall: two kinds of selector",
            text="""
            One of these writes its labels directly under `selector`, the other under
            `selector.matchLabels`. Which kind uses `matchLabels`: a Service or a
            Deployment?
            """,
            answers=["deployment", "a deployment", "the deployment", "deployments"],
            explain="""
            A Deployment. A Service has an older, simpler selector: just the labels.
            """,
        ),
    ],
)
