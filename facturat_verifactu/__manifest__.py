# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "facturaT+ VERI*FACTU",
    "summary": "Send customer invoices to facturaT+, the SEREDON cloud service for VERI*FACTU (Spain)",
    "version": "18.0.1.0.3",
    "category": "Accounting/Localizations",
    "author": "SEREDON",
    "website": "https://seredon.com",
    "support": "contacto@seredon.com",
    "license": "LGPL-3",
    "depends": ["account"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/facturat_security.xml",
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "views/res_config_settings_views.xml",
        "views/account_tax_views.xml",
        "views/res_partner_views.xml",
        "views/account_move_views.xml",
        "wizard/facturat_cancel_wizard_views.xml",
        "report/report_invoice.xml",
    ],
    "images": ["static/description/banner.png"],
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": False,
}
