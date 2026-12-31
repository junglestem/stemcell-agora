from django.apps import AppConfig


class CommonDataConfig(AppConfig):
    name = "apps.commondata"

    def ready(self):
        from django.test import TransactionTestCase

        from . import checks  # noqa: F401

        if getattr(TransactionTestCase, "_agora_budget_reset", False):
            return
        # Django 5.2 calls this classmethod once before each test. The bound
        # method already carries the class, so the wrapper calls the function.
        original = TransactionTestCase._pre_setup.__func__

        def _pre_setup(cls):
            from apps.commondata.collector.budget import reset_request_budget

            reset_request_budget()
            return original(cls)

        TransactionTestCase._pre_setup = classmethod(_pre_setup)
        TransactionTestCase._agora_budget_reset = True
