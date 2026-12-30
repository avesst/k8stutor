from k8stutor.lesson import Lesson, Page, Quiz, Task
from k8stutor.shop import (
    API_YAML, PART_1, WEB_SERVICE, break_shop, explain_fault, fault_answer, require_address, require_tier,
    write_file,
)

FAULTS = ("selector", "port", "pods")
NEED = "deployment/web deployment/api service/web service/api"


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
    check_web_address(k)
    check_api(k)
    return "The shop works again. " + explain_fault(k)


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
    setup=PART_1,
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
            setup=break_shop(FAULTS, NEED),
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
            setup=break_shop(FAULTS, NEED, again=True),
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
