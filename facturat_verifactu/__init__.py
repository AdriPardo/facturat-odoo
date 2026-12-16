from . import models
from . import wizard


def post_init_hook(env):
    """Odoo 17 crons run once unless numbercall is -1. Odoo 18 has no such field."""
    cron = env.ref("facturat_verifactu.ir_cron_facturat_process", raise_if_not_found=False)
    if cron and "numbercall" in cron._fields:
        cron.write({"numbercall": -1})
