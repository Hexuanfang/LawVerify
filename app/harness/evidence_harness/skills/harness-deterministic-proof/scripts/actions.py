"""确定性证明与已核事实。"""
from .verified_facts import _evaluate as verified_fact


def prove(work, connections, authority, catalog, profile, anchors):
    from .payment_tasks import payment_tasks
    return payment_tasks(work, connections, authority, catalog, profile, anchors)


def payment(run, text, sources, *, check_id=None):
    from .payment import local_payment
    return local_payment(run, text, sources, check_id=check_id)


def amount(run, claim, assessment, sources):
    from .payment import verify_amount
    return verify_amount(run, claim, assessment, sources)


def scope(fragment, claim, assessment, evidence):
    from .payment import apply_payment_scope
    return apply_payment_scope(fragment, claim, assessment, evidence)


ACTIONS = {"scope": scope, "verified_fact": verified_fact, "prove": prove, "payment": payment, "amount": amount}
