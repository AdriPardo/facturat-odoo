# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import logging
import threading
from collections import OrderedDict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_datetime

from .facturat_api import FacturatError
from .res_company import AEAT_MODES

_logger = logging.getLogger(__name__)

# facturaT+ invoice states (factura.estado) grouped for Odoo.
REMOTE_DONE = {"aceptada", "aceptada_con_errores", "simulada"}
REMOTE_FAILED = {"rechazada", "error_tecnico"}
REMOTE_CANCELLED = {"anulada"}

MAX_ATTEMPTS = 10
BATCH = 50
STATUS_EVERY = timedelta(minutes=10)
# In test mode (dry_run) facturaT+ never submits to the AEAT on its own: ask less often.
STATUS_EVERY_TEST = timedelta(hours=6)

EU_COUNTRIES = {
    "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "EL", "GR", "ES", "FI", "FR", "HR", "HU",
    "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK",
}

CENT = Decimal("0.01")


def _dec(value):
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def _money(value):
    return str(_dec(value))


class AccountMove(models.Model):
    _inherit = "account.move"

    facturat_state = fields.Selection(
        [
            ("pending", "Pending"),
            ("sent", "Registered"),
            ("accepted", "Accepted"),
            ("error", "Error"),
            ("cancelled", "Cancelled"),
        ],
        string="facturaT+ status",
        copy=False,
        tracking=True,
        index=True,
        help="Pending: waiting to be sent to facturaT+. Registered: facturaT+ has the "
        "VERI*FACTU record, fingerprint and QR; the AEAT answer is pending (in test mode "
        "nothing is sent to the AEAT). Accepted: the AEAT accepted it (or facturaT+ "
        "simulated the submission in test mode). Error: needs attention. Cancelled: "
        "cancellation record sent.",
    )
    facturat_remote_id = fields.Integer(string="facturaT+ ID", copy=False, readonly=True)
    facturat_hash = fields.Char(string="VERI*FACTU fingerprint", copy=False, readonly=True)
    facturat_qr_url = fields.Char(string="VERI*FACTU QR URL", copy=False, readonly=True)
    facturat_qr_image = fields.Binary(string="VERI*FACTU QR", compute="_compute_facturat_qr_image")
    facturat_legend = fields.Char(string="VERI*FACTU legend", copy=False, readonly=True)
    facturat_csv = fields.Char(string="AEAT CSV", copy=False, readonly=True)
    facturat_aeat_mode = fields.Selection(AEAT_MODES, string="AEAT mode", copy=False, readonly=True)
    facturat_last_error = fields.Text(string="facturaT+ last error", copy=False, readonly=True)
    facturat_sent_date = fields.Datetime(string="Sent to facturaT+ on", copy=False, readonly=True)
    facturat_attempts = fields.Integer(string="facturaT+ attempts", copy=False, readonly=True)
    facturat_next_try = fields.Datetime(string="Next facturaT+ attempt", copy=False, readonly=True, index=True)
    facturat_checked_date = fields.Datetime(string="facturaT+ status checked on", copy=False, readonly=True)
    facturat_log_ids = fields.One2many("facturat.log", "move_id", string="facturaT+ log", readonly=True)
    facturat_log_html = fields.Html(string="facturaT+ history", compute="_compute_facturat_log_html", sanitize=False)
    facturat_applies = fields.Boolean(string="Uses facturaT+", compute="_compute_facturat_applies")
    facturat_type = fields.Selection(
        [
            ("F1", "F1 - Invoice"),
            ("F2", "F2 - Simplified invoice"),
            ("F3", "F3 - Invoice replacing simplified invoices"),
            ("R1", "R1 - Corrective: art. 80.1, 80.2, 80.6 LIVA"),
            ("R2", "R2 - Corrective: art. 80.3 LIVA"),
            ("R3", "R3 - Corrective: art. 80.4 LIVA"),
            ("R4", "R4 - Corrective: other causes"),
            ("R5", "R5 - Corrective of simplified invoices"),
        ],
        string="VERI*FACTU type",
        copy=False,
        help="Leave empty to let the module choose: F1 or F2 depending on the customer's VAT number, "
        "and for credit notes the company default (R5 for simplified invoices).",
    )

    # --- computes -------------------------------------------------------------

    @api.depends("facturat_qr_url")
    def _compute_facturat_qr_image(self):
        import base64

        report = self.env["ir.actions.report"]
        for move in self:
            image = False
            if move.facturat_qr_url:
                try:
                    png = report.barcode("QR", move.facturat_qr_url, width=180, height=180)
                    image = base64.b64encode(png)
                except Exception:  # pragma: no cover - depends on reportlab
                    _logger.warning("Could not draw the VERI*FACTU QR for move %s", move.id)
            move.facturat_qr_image = image

    @api.depends("facturat_log_ids")
    def _compute_facturat_log_html(self):
        Log = self.env["facturat.log"]
        labels = dict(Log._fields["operation"]._description_selection(self.env))
        results = dict(Log._fields["result"]._description_selection(self.env))
        for move in self:
            rows = []
            for log in move.facturat_log_ids[:20]:
                rows.append(
                    Markup("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>")
                    % (
                        format_datetime(self.env, log.create_date, dt_format="short"),
                        labels.get(log.operation, log.operation),
                        results.get(log.result, log.result),
                        log.http_status or "",
                        log.message or "",
                    )
                )
            if not rows:
                move.facturat_log_html = False
                continue
            head = Markup(
                "<table class='table table-sm o_facturat_log'><thead><tr><th>%s</th><th>%s</th><th>%s</th>"
                "<th>HTTP</th><th>%s</th></tr></thead><tbody>"
            ) % (_("Date"), _("Operation"), _("Result"), _("Message"))
            move.facturat_log_html = head + Markup("").join(rows) + Markup("</tbody></table>")

    @api.depends("move_type", "state", "company_id")
    def _compute_facturat_applies(self):
        for move in self:
            move.facturat_applies = move._facturat_is_candidate()

    @api.depends("facturat_remote_id", "facturat_state")
    def _compute_show_reset_to_draft_button(self):
        super()._compute_show_reset_to_draft_button()
        for move in self:
            if move.facturat_remote_id and move.facturat_state != "cancelled":
                move.show_reset_to_draft_button = False

    # --- helpers --------------------------------------------------------------

    def _facturat_is_candidate(self):
        self.ensure_one()
        return self.move_type in ("out_invoice", "out_refund") and self.company_id._facturat_has_key()

    def _facturat_external_id(self):
        self.ensure_one()
        uuid = (self.env["ir.config_parameter"].sudo().get_param("database.uuid") or "")[:8]
        return "odoo-%s-%s" % (uuid, self.id)

    @staticmethod
    def _facturat_split_vat(partner):
        """(country, vat without country prefix) of a partner."""
        country = (partner.country_id.code or "").upper()
        vat = (partner.vat or "").replace(" ", "").replace("-", "").replace(".", "").upper()
        if len(vat) > 2 and vat[:2].isalpha() and (vat[:2] == country or vat[:2] in EU_COUNTRIES):
            country = country or vat[:2]
            if vat[:2] in ("ES",):
                vat = vat[2:]
        return country or "ES", vat

    def _facturat_is_simplified(self):
        self.ensure_one()
        partner = self.commercial_partner_id
        return not (partner.vat or "").strip()

    def _facturat_customer(self):
        partner = self.commercial_partner_id
        if not (partner.vat or "").strip():
            return None
        country, vat = self._facturat_split_vat(partner)
        data = {"nombre": (partner.name or "")[:120], "email": partner.email or None}
        if country == "ES":
            data["nif"] = vat
        else:
            data["pais"] = country
            data["tipo_id"] = partner.facturat_id_type or ("02" if country in EU_COUNTRIES else "06")
            data["id_extranjero"] = vat
        return data

    def _facturat_flat_taxes(self, taxes):
        flat = self.env["account.tax"]
        for tax in taxes:
            if tax.amount_type == "group":
                flat |= tax.children_tax_ids
            else:
                flat |= tax
        return flat

    def _facturat_lines(self):
        """Breakdown grouped by treatment, VAT rate and surcharge.

        Each group's tax amount is adjusted so that, per tax, it matches the tax
        journal items of the invoice. Withholdings (negative taxes) are left out:
        VERI*FACTU does not include them.
        """
        self.ensure_one()
        # Signed amounts in company currency: revenue is a credit, so -balance is
        # positive on invoices and negative on credit notes and discount lines.
        groups = OrderedDict()
        per_tax_computed = {}
        for line in self.invoice_line_ids.filtered(lambda l: l.display_type == "product"):
            taxes = self._facturat_flat_taxes(line.tax_ids).filtered(lambda t: t.amount_type in ("percent", "division") and t.amount >= 0)
            vat_taxes = taxes.filtered(lambda t: not t._facturat_is_surcharge())
            surcharge_taxes = taxes - vat_taxes
            if len(vat_taxes) > 1:
                raise UserError(
                    _("Line '%s' has more than one VAT tax; facturaT+ needs one per line.") % (line.name or "")
                )
            vat_tax = vat_taxes[:1]
            treatment = vat_tax.facturat_treatment if vat_tax else "N1"
            rate = Decimal(str(vat_tax.amount if vat_tax else 0))
            surcharge = Decimal(str(sum(surcharge_taxes.mapped("amount")))) if surcharge_taxes else Decimal(0)
            base = _dec(-line.balance)
            key = (treatment, str(rate), str(surcharge))
            group = groups.setdefault(
                key,
                {"base": Decimal(0), "cuota": Decimal(0), "recargo": Decimal(0), "taxes": vat_tax, "rtaxes": surcharge_taxes, "names": []},
            )
            group["base"] += base
            group["names"].append(line.name or "")
            if treatment == "S1":
                cuota = _dec(base * rate / 100)
                rec = _dec(base * surcharge / 100)
                group["cuota"] += cuota
                group["recargo"] += rec
                if vat_tax:
                    per_tax_computed.setdefault(vat_tax.id, []).append((key, "cuota", cuota))
                for rtax in surcharge_taxes:
                    per_tax_computed.setdefault(rtax.id, []).append((key, "recargo", _dec(base * Decimal(str(rtax.amount)) / 100)))
        # Match each tax's total to the tax journal items (rounding per invoice).
        for tax_id, parts in per_tax_computed.items():
            booked = _dec(-sum(self.line_ids.filtered(lambda l: l.tax_line_id.id == tax_id).mapped("balance")))
            computed = sum((p[2] for p in parts), Decimal(0))
            diff = booked - computed
            if diff and abs(diff) <= Decimal("0.05") * max(1, len(parts)):
                key, field, _amount = max(parts, key=lambda p: abs(p[2]))
                groups[key][field] += diff
        lines = []
        for (treatment, rate, surcharge), group in groups.items():
            names = [n for n in group["names"] if n]
            concept = names[0][:200] if len(names) == 1 else _("%s lines") % len(group["names"])
            item = {
                "concepto": concept,
                "base": _money(group["base"]),
            }
            if treatment == "S1":
                item.update({"iva": rate, "cuota": _money(group["cuota"])})
                if Decimal(surcharge):
                    item.update({"recargo": surcharge, "cuota_recargo": _money(group["recargo"])})
            elif treatment == "S2":
                item.update({"calificacion": "S2", "iva": "0", "cuota": "0.00"})
            elif treatment in ("N1", "N2"):
                item.update({"calificacion": treatment, "iva": "0"})
            else:
                item.update({"exencion": treatment, "iva": "0"})
            lines.append(item)
        if not lines:
            raise UserError(_("The invoice has no lines to declare."))
        return lines

    def _facturat_description(self):
        self.ensure_one()
        for text in (self.ref, self.invoice_origin):
            if text and text.strip():
                return text.strip()[:500]
        names = [l.name for l in self.invoice_line_ids if l.display_type == "product" and l.name]
        return (names[0].splitlines()[0] if names else _("Invoice %s") % self.name)[:500]

    def _facturat_payload(self):
        self.ensure_one()
        simplified = self._facturat_is_simplified()
        payload = {
            "id_externo": self._facturat_external_id(),
            "numero": self.name,
            "fecha": fields.Date.to_string(self.invoice_date),
            "descripcion": self._facturat_description(),
            "lineas": self._facturat_lines(),
        }
        customer = self._facturat_customer()
        if customer:
            payload["cliente"] = customer
        if self.move_type == "out_invoice":
            if self.facturat_type and self.facturat_type.startswith("R"):
                raise UserError(_("%s is an invoice: its VERI*FACTU type cannot be a corrective type.") % self.name)
            payload["tipo"] = self.facturat_type or ("F2" if simplified else "F1")
        else:
            if self.facturat_type and not self.facturat_type.startswith("R"):
                raise UserError(_("%s is a credit note: its VERI*FACTU type must be R1 to R5.") % self.name)
            origin = self.reversed_entry_id
            if not origin:
                raise UserError(
                    _("Credit note %s is not linked to the invoice it corrects. Create it with 'Credit note' from that invoice.")
                    % self.name
                )
            payload["tipo"] = self.facturat_type or (
                "R5" if origin._facturat_is_simplified() else (self.company_id.facturat_refund_type or "R1")
            )
            payload["tipo_rectificativa"] = "I"
            payload["rectificada_numero"] = origin.name
            payload["rectificada_fecha"] = fields.Date.to_string(origin.invoice_date)
        return payload

    def _facturat_log(self, operation, result, message="", http_status=None):
        self.env["facturat.log"].sudo().create(
            {
                "move_id": self.id,
                "company_id": self.company_id.id,
                "operation": operation,
                "result": result,
                "http_status": http_status or 0,
                "message": (message or "")[:250],
            }
        )

    def _facturat_apply_remote(self, data):
        """Copy facturaT+'s answer onto the invoice."""
        self.ensure_one()
        remote_state = data.get("estado")
        vals = {
            "facturat_remote_id": data.get("id") or self.facturat_remote_id,
            "facturat_hash": data.get("huella") or self.facturat_hash,
            "facturat_qr_url": data.get("qr_url") or self.facturat_qr_url,
            "facturat_legend": data.get("leyenda") or self.facturat_legend,
            "facturat_csv": data.get("csv_aeat") or self.facturat_csv,
            "facturat_aeat_mode": data.get("modo_aeat") if data.get("modo_aeat") in dict(AEAT_MODES) else self.facturat_aeat_mode,
            "facturat_checked_date": fields.Datetime.now(),
        }
        if remote_state in REMOTE_DONE:
            vals["facturat_state"] = "accepted"
            vals["facturat_last_error"] = False
        elif remote_state in REMOTE_FAILED:
            vals["facturat_state"] = "error"
            vals["facturat_last_error"] = data.get("mensaje_error") or data.get("codigo_error") or remote_state
        elif remote_state in REMOTE_CANCELLED:
            vals["facturat_state"] = "cancelled"
        else:
            vals["facturat_state"] = "sent"
            vals["facturat_last_error"] = False
        previous = self.facturat_state
        self.write(vals)
        if vals["facturat_state"] != previous and vals["facturat_state"] == "error":
            self.message_post(
                body=Markup("<p>%s</p><p>%s</p>")
                % (_("The AEAT did not accept this invoice through facturaT+."), vals["facturat_last_error"] or "")
            )

    def _facturat_schedule_retry(self, error):
        self.ensure_one()
        text = self.company_id._facturat_error_text(error)
        attempts = self.facturat_attempts + 1
        if attempts >= MAX_ATTEMPTS:
            self.write({"facturat_state": "error", "facturat_attempts": attempts, "facturat_last_error": text, "facturat_next_try": False})
            self.message_post(body=escape(_("facturaT+: gave up after %(n)s attempts. Last error: %(err)s", n=attempts, err=text)))
            return
        wait = timedelta(minutes=min(2 ** attempts, 360))
        if getattr(error, "retry_after", None):
            wait = max(wait, timedelta(seconds=error.retry_after))
        self.write(
            {
                "facturat_state": "pending",
                "facturat_attempts": attempts,
                "facturat_last_error": text,
                "facturat_next_try": fields.Datetime.now() + wait,
            }
        )
        if attempts == 1:
            self.message_post(body=escape(_("facturaT+ could not be reached; it will retry automatically. %s") % text))

    # --- sending --------------------------------------------------------------

    def _facturat_send_one(self):
        """Send one invoice. Never raises: errors are stored on the invoice."""
        self.ensure_one()
        company = self.company_id
        reason = company._facturat_block_reason()
        if reason:
            self.write({"facturat_state": "error", "facturat_last_error": reason, "facturat_next_try": False})
            self._facturat_log("send", "error", reason)
            return False
        try:
            payload = self._facturat_payload()
        except UserError as exc:
            message = exc.args[0] if exc.args else str(exc)
            self.write({"facturat_state": "error", "facturat_last_error": message, "facturat_next_try": False})
            self._facturat_log("send", "error", message)
            self.message_post(body=escape(_("facturaT+: the invoice was not sent. %s") % message))
            return False
        try:
            data = company._facturat_client().send_invoice(payload)
        except FacturatError as exc:
            text = company._facturat_error_text(exc)
            if exc.retry:
                self._facturat_log("send", "retry", text, exc.status)
                self._facturat_schedule_retry(exc)
            else:
                self.write({"facturat_state": "error", "facturat_last_error": text, "facturat_next_try": False})
                self._facturat_log("send", "error", text, exc.status)
                self.message_post(body=escape(_("facturaT+ rejected the invoice: %s") % text))
            return False
        self.write(
            {
                "facturat_sent_date": fields.Datetime.now(),
                "facturat_attempts": self.facturat_attempts + 1,
                "facturat_next_try": False,
            }
        )
        self._facturat_apply_remote(data)
        self._facturat_log("send", "ok", data.get("mensaje") or data.get("accion") or "", 202)
        self.message_post(
            body=escape(
                _("Registered in facturaT+ (ID %(id)s). %(msg)s", id=data.get("id"), msg=data.get("mensaje") or "")
            )
        )
        return True

    def _facturat_refresh_one(self):
        self.ensure_one()
        if not self.facturat_remote_id:
            return False
        try:
            data = self.company_id._facturat_client().invoice_status(self.facturat_remote_id)
        except FacturatError as exc:
            self._facturat_log(
                "status", "retry" if exc.retry else "error", self.company_id._facturat_error_text(exc), exc.status
            )
            self.facturat_checked_date = fields.Datetime.now()
            return False
        self._facturat_apply_remote(data)
        self._facturat_log("status", "ok", data.get("hacienda") or data.get("estado") or "", 200)
        return True

    def _facturat_enqueue(self):
        to_queue = self.filtered(lambda m: m._facturat_is_candidate() and not m.facturat_remote_id)
        if not to_queue:
            return
        to_queue.write(
            {"facturat_state": "pending", "facturat_next_try": fields.Datetime.now(), "facturat_last_error": False}
        )
        cron = self.env.ref("facturat_verifactu.ir_cron_facturat_process", raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        posted.filtered(lambda m: m.company_id.facturat_auto_send)._facturat_enqueue()
        return posted

    # --- buttons --------------------------------------------------------------

    def action_facturat_send(self):
        for move in self:
            if move.state != "posted":
                raise UserError(_("Only confirmed invoices can be sent to facturaT+."))
            if move.move_type not in ("out_invoice", "out_refund"):
                raise UserError(_("Only customer invoices and credit notes go to facturaT+."))
            move.company_id._facturat_check_ready()
            if move.facturat_state in ("accepted", "cancelled"):
                continue
            if move.facturat_remote_id:
                move._facturat_refresh_one()
            else:
                move._facturat_send_one()
        return True

    def action_facturat_refresh(self):
        for move in self.filtered("facturat_remote_id"):
            move._facturat_refresh_one()
        return True

    def action_facturat_cancel_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "facturat.cancel.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_move_id": self.id},
        }

    def button_draft(self):
        locked = self.filtered(lambda m: m.facturat_remote_id and m.facturat_state != "cancelled")
        if locked:
            raise UserError(
                _(
                    "%s is registered in facturaT+ and cannot go back to draft. Issue a credit note, "
                    "or cancel its VERI*FACTU record first if it was issued by mistake."
                )
                % ", ".join(locked.mapped("name"))
            )
        return super().button_draft()

    # --- cron -----------------------------------------------------------------

    def _facturat_commit(self):
        # Keep each invoice's result even if a later one fails. Not in tests.
        if not getattr(threading.current_thread(), "testing", False):
            self.env.cr.commit()  # pylint: disable=invalid-commit

    @api.model
    def _cron_facturat_process(self):
        now = fields.Datetime.now()
        pending = self.search(
            [
                ("facturat_state", "=", "pending"),
                ("state", "=", "posted"),
                "|",
                ("facturat_next_try", "=", False),
                ("facturat_next_try", "<=", now),
            ],
            order="facturat_next_try asc, id asc",
            limit=BATCH,
        )
        for move in pending:
            move._facturat_send_one()
            self._facturat_commit()
        to_check = self.search(
            [
                ("facturat_state", "=", "sent"),
                ("facturat_remote_id", "!=", False),
                "|",
                ("facturat_checked_date", "=", False),
                ("facturat_checked_date", "<=", now - STATUS_EVERY),
            ],
            order="facturat_checked_date asc, id asc",
            limit=BATCH,
        )
        for move in to_check:
            if move.facturat_aeat_mode == "dry_run" and move.facturat_checked_date and move.facturat_checked_date > now - STATUS_EVERY_TEST:
                continue
            move._facturat_refresh_one()
            self._facturat_commit()
        return True
