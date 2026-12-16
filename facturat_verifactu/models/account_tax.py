# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import re

from odoo import fields, models

TREATMENTS = [
    ("S1", "S1 - Subject and not exempt"),
    ("S2", "S2 - Subject, reverse charge"),
    ("N1", "N1 - Not subject (arts. 7, 14 and others)"),
    ("N2", "N2 - Not subject (place of supply rules)"),
    ("E1", "E1 - Exempt (art. 20 LIVA)"),
    ("E2", "E2 - Exempt (art. 21 LIVA, exports)"),
    ("E3", "E3 - Exempt (art. 22 LIVA)"),
    ("E4", "E4 - Exempt (arts. 23 and 24 LIVA)"),
    ("E5", "E5 - Exempt (art. 25 LIVA, intra-EU)"),
    ("E6", "E6 - Exempt (other)"),
]

_RECARGO = re.compile(r"recargo|\bR\.?\s?E\.?\b", re.IGNORECASE)


class AccountTax(models.Model):
    _inherit = "account.tax"

    facturat_treatment = fields.Selection(
        TREATMENTS,
        string="VERI*FACTU treatment",
        default="S1",
        help="How facturaT+ declares the invoice lines that carry this tax.",
    )
    facturat_surcharge = fields.Boolean(
        string="Equivalence surcharge (recargo)",
        help="Tick for recargo de equivalencia taxes. Taxes whose name contains "
        "'recargo' or 'RE' are detected automatically.",
    )

    def _facturat_is_surcharge(self):
        self.ensure_one()
        return bool(self.facturat_surcharge or _RECARGO.search(self.name or "") or _RECARGO.search(self.description or ""))
