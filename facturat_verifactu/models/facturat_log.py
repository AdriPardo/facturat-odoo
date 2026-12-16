# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class FacturatLog(models.Model):
    """Technical trace of each call to facturaT+. Never stores the API key."""

    _name = "facturat.log"
    _description = "facturaT+ call log"
    _order = "id desc"

    move_id = fields.Many2one("account.move", string="Invoice", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one("res.company", string="Company", required=True, index=True)
    operation = fields.Selection(
        [("send", "Send"), ("status", "Status"), ("cancel", "Cancellation")], required=True
    )
    result = fields.Selection([("ok", "OK"), ("retry", "Will retry"), ("error", "Error")], required=True)
    http_status = fields.Integer(string="HTTP status")
    message = fields.Char(string="Message")
