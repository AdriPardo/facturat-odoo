# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models

ID_TYPES = [
    ("02", "02 - EU VAT number (NIF-IVA)"),
    ("03", "03 - Passport"),
    ("04", "04 - Official ID document of the country"),
    ("05", "05 - Residence certificate"),
    ("06", "06 - Other supporting document"),
    ("07", "07 - Not registered"),
]


class ResPartner(models.Model):
    _inherit = "res.partner"

    facturat_id_type = fields.Selection(
        ID_TYPES,
        string="VERI*FACTU ID type",
        help="For customers outside Spain. Empty: 02 if the country is in the EU, 06 otherwise.",
    )
