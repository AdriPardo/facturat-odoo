# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from markupsafe import escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.facturat_api import FacturatError


class FacturatCancelWizard(models.TransientModel):
    """Send a VERI*FACTU cancellation record (anulación) through facturaT+.

    Only for invoices issued by mistake. A wrong amount or customer is fixed
    with a credit note, not with a cancellation.
    """

    _name = "facturat.cancel.wizard"
    _description = "facturaT+ cancellation"

    move_id = fields.Many2one("account.move", required=True, readonly=True)
    company_id = fields.Many2one(related="move_id.company_id", store=True)
    confirm = fields.Boolean(string="The invoice was issued by mistake and the operation never took place")

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        move = self.env["account.move"].browse(values.get("move_id") or self.env.context.get("default_move_id"))
        if move and not move.facturat_remote_id:
            raise UserError(_("This invoice is not registered in facturaT+."))
        return values

    def action_confirm(self):
        self.ensure_one()
        move = self.move_id
        if not self.confirm:
            raise UserError(_("Confirm that the invoice was issued by mistake."))
        if not move.facturat_remote_id or move.facturat_state == "cancelled":
            raise UserError(_("There is nothing to cancel in facturaT+ for this invoice."))
        move.company_id._facturat_check_ready()
        try:
            data = move.company_id._facturat_client().cancel_invoice(move.facturat_remote_id)
        except FacturatError as exc:
            text = move.company_id._facturat_error_text(exc)
            move._facturat_log("cancel", "retry" if exc.retry else "error", text, exc.status)
            raise UserError(_("facturaT+ could not cancel the record: %s") % text) from None
        move.write({"facturat_state": "cancelled", "facturat_last_error": False})
        move._facturat_log("cancel", "ok", data.get("estado") or "", 201)
        move.message_post(
            body=escape(
                _("VERI*FACTU cancellation record sent through facturaT+ (record %s). You can now reset the invoice to draft or cancel it.")
                % (data.get("id") or "-")
            )
        )
        return {"type": "ir.actions.act_window_close"}
