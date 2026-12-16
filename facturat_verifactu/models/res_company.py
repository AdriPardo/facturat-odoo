# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .facturat_api import DEFAULT_URL, FacturatClient, FacturatError

# Modules that also register invoices with the AEAT (VERI*FACTU, SII or
# TicketBAI). With any of them installed the same invoice could be registered
# twice, so facturaT+ does not send unless an administrator confirms that the
# other module does not handle this company.
CONFLICTING_MODULES = (
    "l10n_es_edi_verifactu",
    "l10n_es_verifactu_oca",
    "l10n_es_verifactu",
    "l10n_es_facturae_verifactu",
    "l10n_es_edi_sii",
    "l10n_es_aeat_sii_oca",
    "l10n_es_edi_tbai",
    "l10n_es_ticketbai",
    "l10n_es_ticketbai_api",
)

AEAT_MODES = [
    ("dry_run", "Test (not sent to the AEAT)"),
    ("sandbox", "AEAT test environment"),
    ("production", "Production"),
]

REFUND_TYPES = [
    ("R1", "R1 - Art. 80.1, 80.2 and 80.6 LIVA / legal error"),
    ("R2", "R2 - Art. 80.3 LIVA (insolvency)"),
    ("R3", "R3 - Art. 80.4 LIVA (bad debts)"),
    ("R4", "R4 - Other causes"),
]


class ResCompany(models.Model):
    _inherit = "res.company"

    facturat_url = fields.Char(string="facturaT+ URL", default=DEFAULT_URL)
    facturat_api_key = fields.Char(
        string="facturaT+ API key",
        groups="base.group_system",
        copy=False,
        help="Generated in facturaT+ > My account > API. It is shown only once there.",
    )
    facturat_auto_send = fields.Boolean(
        string="Send to facturaT+ when an invoice is confirmed",
        default=True,
    )
    facturat_refund_type = fields.Selection(
        REFUND_TYPES,
        string="Default corrective invoice type",
        default="R1",
        help="VERI*FACTU type used for credit notes of full invoices. "
        "Credit notes of simplified invoices are always R5.",
    )
    facturat_conflict_ack = fields.Boolean(
        string="Another AEAT module is installed but does not handle this company",
        copy=False,
        help="Tick only if the other VERI*FACTU, SII or TicketBAI module installed in this "
        "database is not used for this company. Otherwise the same invoice could be "
        "registered twice.",
    )

    @api.model
    def _facturat_error_text(self, exc):
        """User-facing, translated text for a FacturatError."""
        code = getattr(exc, "code", None)
        detail = getattr(exc, "detail", None) or ""
        status = getattr(exc, "status", None) or ""
        if code == "https":
            return _("The facturaT+ URL must use HTTPS.")
        if code == "missing_key":
            return _("Missing facturaT+ API key.")
        if code == "network":
            return _("Could not reach facturaT+ (%s).") % detail
        if code == "unauthorized":
            return _("facturaT+ rejected the API key (wrong, revoked or from another account).")
        if code == "forbidden":
            return _("facturaT+ refused the request: %s") % detail
        if code == "rate_limit":
            return _("facturaT+ asks to slow down: %s") % detail
        if code == "unavailable":
            return _("facturaT+ is not available right now (HTTP %s).") % status
        if code == "rejected":
            return detail or (_("facturaT+ answered HTTP %s.") % status)
        return str(exc)

    def _facturat_has_key(self):
        self.ensure_one()
        return bool(self.sudo().facturat_api_key)

    def _facturat_client(self):
        self.ensure_one()
        company = self.sudo()
        if not company.facturat_api_key:
            raise FacturatError(_("facturaT+ is not configured for %s: add the API key in Settings.") % self.name)
        return FacturatClient(company.facturat_url or DEFAULT_URL, company.facturat_api_key)

    def _facturat_conflicting_modules(self):
        mods = self.env["ir.module.module"].sudo().search(
            [("name", "in", CONFLICTING_MODULES), ("state", "in", ("installed", "to upgrade"))]
        )
        return mods.mapped("name")

    def _facturat_block_reason(self):
        """Why facturaT+ must not register this company's invoices, or False."""
        self.ensure_one()
        if "l10n_es_edi_verifactu_required" in self._fields and self.l10n_es_edi_verifactu_required:
            return _(
                "Odoo's own Veri*Factu is enabled for %s. Disable it or facturaT+ "
                "would register the same invoices a second time."
            ) % self.name
        if self._facturat_conflicting_modules() and not self.facturat_conflict_ack:
            return _(
                "Another AEAT module is installed (%s). Confirm in Settings that it does "
                "not handle %s before sending to facturaT+."
            ) % (", ".join(self._facturat_conflicting_modules()), self.name)
        if self.currency_id.name != "EUR":
            return _("facturaT+ only accepts companies that keep their books in EUR.")
        return False

    def _facturat_check_ready(self):
        self.ensure_one()
        reason = self._facturat_block_reason()
        if reason:
            raise UserError(reason)
        if not self._facturat_has_key():
            raise UserError(_("Add the facturaT+ API key for %s in Settings > Invoicing.") % self.name)
