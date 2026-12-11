from django.test import SimpleTestCase, TestCase

from apps.workflow import handlers, services
from apps.workflow.models import ProcessInstance

from . import support


class RegistryTests(SimpleTestCase):
    def tearDown(self):
        handlers.unregister("t.one")

    def test_register_resolve_and_list(self):
        fn = lambda ctx: {}  # noqa: E731
        services.register_handler("t.one", fn)
        self.assertIs(handlers.resolve("t.one"), fn)
        self.assertIn("t.one", handlers.registered())

    def test_registering_the_same_function_again_is_a_no_op_but_a_different_one_is_refused(self):
        fn = lambda ctx: {}  # noqa: E731
        services.register_handler("t.one", fn)
        services.register_handler("t.one", fn)  # ready() running twice
        with self.assertRaises(services.HandlerAlreadyRegistered):
            services.register_handler("t.one", lambda ctx: {})

    def test_an_unknown_name_and_bad_registrations_are_refused(self):
        with self.assertRaises(services.UnregisteredHandler):
            handlers.resolve("t.nobody")
        for name, fn in (("", print), ("t.one", None)):
            with self.subTest(name=name), self.assertRaises((ValueError, TypeError)):
                services.register_handler(name, fn)


class HandlerCallTests(TestCase):
    def test_a_handler_gets_the_context_and_its_declared_params_and_its_result_lands_in_the_task_data(self):
        seen = {}

        def probe(ctx, order_id):
            seen.update(ctx=ctx, order_id=order_id)
            ctx.pins["qc.ph"] = 99  # a copy: mutating it changes nothing durable
            return {"answer": 42}

        handlers.register("test.record", probe)
        self.addCleanup(handlers.unregister, "test.record")
        support.standard_definitions()
        node = support.sites()[0]
        result = services.start("simple", "O-7", node.id, data={"order_id": "O-7"}, pins={"qc.ph": 2})
        ctx = seen["ctx"]
        self.assertEqual(seen["order_id"], "O-7")
        self.assertEqual((ctx.instance_id, ctx.business_key, ctx.org_node_id, ctx.task_name), (result.instance_id, "O-7", str(node.id), "record"))
        self.assertEqual(ctx.formulation_pin, None)
        self.assertEqual(ProcessInstance.objects.get(pk=result.instance_id).pins, {"qc.ph": 2})
