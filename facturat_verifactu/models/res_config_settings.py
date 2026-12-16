# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models

from .facturat_api import DEFAULT_URL, FacturatClient, FacturatError


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    facturat_url = fields.Char(related="company_id.facturat_url", readonly=False)
    facturat_api_key = fields.Char(related="company_id.facturat_api_key", readonly=False)
    facturat_auto_send = fields.Boolean(related="company_id.facturat_auto_send", readonly=False)
    facturat_refund_type = fields.Selection(related="company_id.facturat_refund_type", readonly=False)
    facturat_conflict_ack = fields.Boolean(related="company_id.facturat_conflict_ack", readonly=False)
    facturat_conflicts = fields.Char(string="Other AEAT modules installed", compute="_compute_facturat_conflicts")

    @api.depends("company_id")
    def _compute_facturat_conflicts(self):
        for rec in self:
            rec.facturat_conflicts = ", ".join(rec.company_id._facturat_conflicting_modules())

    def action_facturat_test_connection(self):
        """Check the URL and key typed in the form (saved or not)."""
        self.ensure_one()
        title = _("facturaT+ connection")
        try:
            client = FacturatClient(self.facturat_url or DEFAULT_URL, self.facturat_api_key)
            data = client.account()
        except FacturatError as exc:
            return self._facturat_notify(title, self.env["res.company"]._facturat_error_text(exc), "danger")
        account = data.get("cuenta") or {}
        companies = data.get("empresas") or []
        nifs = [c.get("nif") for c in companies if c.get("nif")]
        mode = data.get("modo_aeat") or "?"
        lines = [
            _("Connected to account %(name)s (%(nif)s).", name=account.get("nombre") or "-", nif=account.get("nif") or "-"),
            _("AEAT mode: %s.", dict(self.env["account.move"]._fields["facturat_aeat_mode"]._description_selection(self.env)).get(mode, mode)),
        ]
        if mode == "dry_run":
            lines.append(_("Test mode: invoices are registered in facturaT+ but not sent to the AEAT."))
        own_vat = (self.company_id.vat or "").upper().replace("ES", "", 1) if (self.company_id.vat or "").upper().startswith("ES") else (self.company_id.vat or "").upper()
        kind = "success"
        if own_vat and nifs and own_vat not in nifs:
            lines.append(
                _("Warning: this company's VAT (%(vat)s) is not the one in facturaT+ (%(nifs)s).", vat=own_vat, nifs=", ".join(nifs))
            )
            kind = "warning"
        return self._facturat_notify(title, " ".join(lines), kind)

    def _facturat_notify(self, title, message, kind):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": title, "message": message, "type": kind, "sticky": kind != "success"},
        }
