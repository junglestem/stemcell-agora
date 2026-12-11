"""BPMN fixtures for the workflow tests. Every service task names a handler the test registers; no fixture uses a script."""

HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core"
  id="Defs" targetNamespace="http://agora.example/bpmn">
"""
TAIL = "</bpmn:definitions>\n"


def service(task_id: str, handler: str, *, params: str = "order_id", result: str | None = None) -> str:
    """A service task calling `handler` with each name in `params` (space separated) read from the engine variable of that name."""
    result = result or f"{task_id}_result"
    parameters = "".join(f'<spiffworkflow:parameter id="{p}" type="str" value="{p}"/>' for p in params.split())
    return f"""    <bpmn:serviceTask id="{task_id}" name="{task_id}">
      <bpmn:extensionElements>
        <spiffworkflow:serviceTaskOperator id="{handler}" resultVariable="{result}">
          <spiffworkflow:parameters>{parameters}</spiffworkflow:parameters>
        </spiffworkflow:serviceTaskOperator>
      </bpmn:extensionElements>
    </bpmn:serviceTask>
"""


def flow(source: str, target: str) -> str:
    return f'    <bpmn:sequenceFlow id="{source}__{target}" sourceRef="{source}" targetRef="{target}"/>\n'


# start -> record (service) -> approve (user task) -> end
SIMPLE = (
    HEAD + '  <bpmn:process id="simple" isExecutable="true">\n'
    + '    <bpmn:startEvent id="start"/>\n' + flow("start", "record") + service("record", "test.record")
    + flow("record", "approve") + '    <bpmn:userTask id="approve" name="Approve the order"/>\n'
    + flow("approve", "end") + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)

# start -> s1..s5 (service) -> wait (user task) -> end: five automatic steps for the step budget
CHAIN = (
    HEAD + '  <bpmn:process id="chain" isExecutable="true">\n    <bpmn:startEvent id="start"/>\n'
    + flow("start", "s1")
    + "".join(service(f"s{i}", "test.record") + flow(f"s{i}", f"s{i + 1}" if i < 5 else "wait") for i in range(1, 6))
    + '    <bpmn:userTask id="wait" name="Wait"/>\n' + flow("wait", "end") + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)

# The order shape from the E0 spike: a parallel fork into production (user task + non-interrupting 4 s escalation timer), shipping
# (service, then a user task) and billing (service, then a delivered message), a join, a review user task, end.
ORDER = (
    HEAD + '  <bpmn:message id="Msg_payment" name="payment_received"/>\n  <bpmn:process id="order" isExecutable="true">\n'
    + '    <bpmn:startEvent id="start"/>\n' + flow("start", "validate") + service("validate", "test.record") + flow("validate", "fork")
    + '    <bpmn:parallelGateway id="fork"/>\n'
    + flow("fork", "produce") + flow("fork", "book") + flow("fork", "invoice")
    # production: user task with a non-interrupting timer escalation
    + '    <bpmn:userTask id="produce" name="Produce goods"/>\n'
    + """    <bpmn:boundaryEvent id="stale_prod" attachedToRef="produce" cancelActivity="false">
      <bpmn:timerEventDefinition><bpmn:timeDuration xsi:type="bpmn:tFormalExpression">"PT4S"</bpmn:timeDuration></bpmn:timerEventDefinition>
    </bpmn:boundaryEvent>
"""
    + flow("stale_prod", "escalate") + service("escalate", "test.record") + flow("escalate", "esc_end") + '    <bpmn:endEvent id="esc_end"/>\n'
    + flow("produce", "join")
    # shipping: service, then a user task
    + service("book", "test.record") + flow("book", "ship") + '    <bpmn:userTask id="ship" name="Ship order"/>\n' + flow("ship", "join")
    # billing: service, then a message catch
    + service("invoice", "test.record") + flow("invoice", "payment")
    + '    <bpmn:intermediateCatchEvent id="payment" name="Payment received"><bpmn:messageEventDefinition messageRef="Msg_payment"/></bpmn:intermediateCatchEvent>\n'
    + flow("payment", "join")
    + '    <bpmn:parallelGateway id="join"/>\n' + flow("join", "review") + '    <bpmn:userTask id="review" name="Release review"/>\n'
    + flow("review", "end") + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)

# A service task whose handler raises.
BOOM = (
    HEAD + '  <bpmn:process id="boom" isExecutable="true">\n    <bpmn:startEvent id="start"/>\n'
    + flow("start", "ok") + service("ok", "test.record") + flow("ok", "bad") + service("bad", "test.boom") + flow("bad", "end")
    + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)

# A service task naming a handler nobody registered.
UNREGISTERED = (
    HEAD + '  <bpmn:process id="unregistered" isExecutable="true">\n    <bpmn:startEvent id="start"/>\n'
    + flow("start", "ghost") + service("ghost", "nobody.registered.this") + flow("ghost", "end")
    + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)

# A preScript on a user task: arbitrary Python, which the runtime refuses (E0 finding 3).
PRESCRIPT = (
    HEAD + '  <bpmn:process id="prescript" isExecutable="true">\n    <bpmn:startEvent id="start"/>\n'
    + flow("start", "t")
    + """    <bpmn:userTask id="t" name="t">
      <bpmn:extensionElements><spiffworkflow:preScript>import os; x = os.getcwd()</spiffworkflow:preScript></bpmn:extensionElements>
    </bpmn:userTask>
"""
    + flow("t", "end") + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)

# A service task with no operator: the Spiff parser rejects it at parse (the plain parser would leave it hanging).
NO_OPERATOR = (
    HEAD + '  <bpmn:process id="nooperator" isExecutable="true">\n    <bpmn:startEvent id="start"/>\n'
    + flow("start", "svc") + '    <bpmn:serviceTask id="svc" name="svc"/>\n' + flow("svc", "end")
    + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + TAIL
)
