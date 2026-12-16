# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import logging
from datetime import timedelta
from unittest.mock import patch

import requests

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.facturat_verifactu.models.facturat_api import FacturatClient, FacturatError

CLIENT = "odoo.addons.facturat_verifactu.models.facturat_api.FacturatClient"
KEY_A = "ftk_aaaa1111_secretoDeLaEmpresaA_no_debe_salir"
KEY_B = "ftk_bbbb2222_secretoDeLaEmpresaB_no_debe_salir"


def _ok(numero, estado="simulada", remote_id=101):
    return {
        "ok": True,
        "creada": True,
        "id": remote_id,
        "estado": estado,
        "numero": numero,
        "huella": "A1B2C3",
        "qr_url": "https://prewww2.aeat.es/wlpl/TIKE-CONT/ValidarQR?nif=B00000001&numserie=%s" % numero,
        "leyenda": "VERI*FACTU",
        "mensaje": "Factura registrada.",
    }


@tagged("post_install", "-at_install")
class TestFacturat(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.eur = cls.env.ref("base.EUR")
        cls.eur.active = True
        cls.es = cls.env.ref("base.es")
        cls.company_a = cls._make_company("Empresa A Odoo", "ESB00000001", KEY_A)
        cls.company_b = cls._make_company("Empresa B Odoo", "ESB00000002", KEY_B)
        cls.customer = cls.env["res.partner"].create(
            {"name": "Cliente Uno S.L.", "vat": "ESB12345674", "country_id": cls.es.id, "email": "c@uno.example"}
        )
        cls.consumer = cls.env["res.partner"].create({"name": "Consumidor final", "country_id": cls.es.id})
        cls.env.user.write({"company_ids": [(4, cls.company_a.id), (4, cls.company_b.id)], "company_id": cls.company_a.id})

    @classmethod
    def _make_company(cls, name, vat, key):
        company = cls.env["res.company"].create(
            {"name": name, "vat": vat, "country_id": cls.es.id, "currency_id": cls.eur.id}
        )
        company.write({"facturat_api_key": key, "facturat_url": "https://facturat.test.example"})
        env = cls.env(context=dict(cls.env.context, allowed_company_ids=[company.id]))
        Account = env["account.account"].with_company(company)

        def account(code, name, kind):
            vals = {"code": code, "name": name, "account_type": kind}
            if "company_id" in Account._fields:
                vals["company_id"] = company.id
            return Account.create(vals)

        income = account("700000", "Ventas", "income")
        receivable = account("430000", "Clientes", "asset_receivable")
        vat_out = account("477000", "IVA repercutido", "liability_current")
        journal = env["account.journal"].with_company(company).create(
            {"name": "Ventas", "code": "VEN", "type": "sale", "company_id": company.id, "default_account_id": income.id}
        )
        company.partner_id.with_company(company).property_account_receivable_id = receivable

        group_vals = {"name": "IVA", "company_id": company.id}
        if "country_id" in env["account.tax.group"]._fields:
            group_vals["country_id"] = cls.es.id
        tax_group = env["account.tax.group"].with_company(company).create(group_vals)

        def tax(name, amount, **extra):
            vals = {
                "tax_group_id": tax_group.id,
                "name": name,
                "amount": amount,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "country_id": cls.es.id,
                "invoice_repartition_line_ids": [
                    (0, 0, {"repartition_type": "base"}),
                    (0, 0, {"repartition_type": "tax", "account_id": vat_out.id}),
                ],
                "refund_repartition_line_ids": [
                    (0, 0, {"repartition_type": "base"}),
                    (0, 0, {"repartition_type": "tax", "account_id": vat_out.id}),
                ],
            }
            vals.update(extra)
            return env["account.tax"].with_company(company).create(vals)

        setattr(cls, "journal_%s" % key[4:8], journal)
        setattr(cls, "receivable_%s" % key[4:8], receivable)
        setattr(cls, "iva21_%s" % key[4:8], tax("IVA 21%", 21))
        setattr(cls, "iva10_%s" % key[4:8], tax("IVA 10%", 10))
        setattr(cls, "re52_%s" % key[4:8], tax("Recargo de equivalencia 5,2%", 5.2))
        setattr(cls, "exento_%s" % key[4:8], tax("Exento exportación", 0, facturat_treatment="E2"))
        return company

    def setUp(self):
        super().setUp()
        for partner in (self.customer, self.consumer):
            for key in ("aaaa", "bbbb"):
                company = self.company_a if key == "aaaa" else self.company_b
                partner.with_company(company).property_account_receivable_id = getattr(self, "receivable_%s" % key)

    def _invoice(self, company=None, partner=None, lines=None, move_type="out_invoice", post=True, **extra):
        company = company or self.company_a
        key = "aaaa" if company == self.company_a else "bbbb"
        env = self.env(context=dict(self.env.context, allowed_company_ids=[company.id], default_move_type=move_type))
        lines = lines or [(100.0, getattr(self, "iva21_%s" % key))]
        vals = {
            "move_type": move_type,
            "partner_id": (partner or self.customer).id,
            "invoice_date": fields.Date.today(),
            "journal_id": getattr(self, "journal_%s" % key).id,
            "company_id": company.id,
            "invoice_line_ids": [
                (0, 0, {"name": "Servicio %s" % i, "quantity": 1, "price_unit": price, "tax_ids": [(6, 0, taxes.ids)]})
                for i, (price, taxes) in enumerate(lines)
            ],
        }
        vals.update(extra)
        move = env["account.move"].create(vals)
        if post:
            move.action_post()
        return move

    def _run_cron(self):
        self.env["account.move"]._cron_facturat_process()

    # --- sending -----------------------------------------------------------

    def test_post_queues_and_cron_sends(self):
        sent = []

        def fake_send(client, payload):
            sent.append((client._api_key, payload))
            return _ok(payload["numero"])

        with patch(CLIENT + ".send_invoice", autospec=True, side_effect=fake_send):
            move = self._invoice()
            self.assertEqual(move.facturat_state, "pending")
            self._run_cron()
        self.assertEqual(move.facturat_state, "accepted")
        self.assertEqual(move.facturat_remote_id, 101)
        self.assertEqual(move.facturat_hash, "A1B2C3")
        self.assertTrue(move.facturat_qr_url.startswith("https://"))
        self.assertTrue(move.facturat_qr_image)
        self.assertEqual(move.facturat_legend, "VERI*FACTU")
        self.assertTrue(move.facturat_sent_date)
        key, payload = sent[0]
        self.assertEqual(key, KEY_A)
        self.assertEqual(payload["numero"], move.name)
        self.assertEqual(payload["tipo"], "F1")
        self.assertEqual(payload["fecha"], fields.Date.to_string(move.invoice_date))
        self.assertEqual(payload["cliente"]["nif"], "B12345674")
        self.assertTrue(payload["id_externo"].startswith("odoo-"))
        self.assertEqual(payload["lineas"], [{"concepto": "Servicio 0", "base": "100.00", "iva": "21.0", "cuota": "21.00"}])
        log = move.facturat_log_ids
        self.assertEqual(log.mapped("result"), ["ok"])
        self.assertIn("ok", log.mapped("result"))

    def test_send_does_not_block_posting_when_service_down(self):
        boom = FacturatError("Could not reach facturaT+ (ConnectionError).", retry=True)
        with patch(CLIENT + ".send_invoice", side_effect=boom):
            move = self._invoice()
            self._run_cron()
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.facturat_state, "pending")
        self.assertEqual(move.facturat_attempts, 1)
        self.assertGreater(move.facturat_next_try, fields.Datetime.now() + timedelta(seconds=90))
        self.assertIn("ConnectionError", move.facturat_last_error)
        self.assertEqual(move.facturat_log_ids.mapped("result"), ["retry"])

    def test_retry_waits_and_then_succeeds(self):
        calls = []

        def flaky(payload):
            calls.append(1)
            if len(calls) == 1:
                raise FacturatError("facturaT+ is not available right now (HTTP 503).", status=503, retry=True)
            return _ok(payload["numero"])

        with patch(CLIENT + ".send_invoice", side_effect=flaky):
            move = self._invoice()
            self._run_cron()
            self._run_cron()  # too early: not retried
            self.assertEqual(len(calls), 1)
            move.facturat_next_try = fields.Datetime.now() - timedelta(seconds=1)
            self._run_cron()
        self.assertEqual(len(calls), 2)
        self.assertEqual(move.facturat_state, "accepted")
        self.assertEqual(move.facturat_attempts, 2)

    def test_backoff_grows_and_gives_up(self):
        from odoo.addons.facturat_verifactu.models.account_move import MAX_ATTEMPTS

        with patch(CLIENT + ".send_invoice", side_effect=FacturatError("down", status=502, retry=True)):
            move = self._invoice()
            waits = []
            for _ in range(MAX_ATTEMPTS):
                before = fields.Datetime.now()
                move.facturat_next_try = before - timedelta(seconds=1)
                self._run_cron()
                if move.facturat_next_try:
                    waits.append(move.facturat_next_try - before)
        self.assertEqual(move.facturat_state, "error")
        self.assertEqual(move.facturat_attempts, MAX_ATTEMPTS)
        self.assertTrue(all(a <= b for a, b in zip(waits, waits[1:])))

    def test_rejected_data_goes_to_error_without_retry(self):
        err = FacturatError("lineas.0.base: Input should be a valid decimal", status=422, retry=False)
        with patch(CLIENT + ".send_invoice", side_effect=err):
            move = self._invoice()
            self._run_cron()
        self.assertEqual(move.facturat_state, "error")
        self.assertFalse(move.facturat_next_try)
        self.assertIn("decimal", move.facturat_last_error)
        self.assertTrue(any("decimal" in (m.body or "") for m in move.message_ids))

    def test_auto_send_off_needs_the_button(self):
        self.company_a.facturat_auto_send = False
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: _ok(p["numero"])) as send:
            move = self._invoice()
            self.assertFalse(move.facturat_state)
            self._run_cron()
            send.assert_not_called()
            move.action_facturat_send()
        self.assertEqual(move.facturat_state, "accepted")

    def test_test_mode_is_shown_and_polled_less(self):
        answer = dict(_ok("X", estado="pendiente"), modo_aeat="dry_run")
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: dict(answer, numero=p["numero"])):
            move = self._invoice()
            self._run_cron()
        self.assertEqual(move.facturat_state, "sent")
        self.assertEqual(move.facturat_aeat_mode, "dry_run")
        with patch(CLIENT + ".invoice_status", return_value=answer) as status:
            move.facturat_checked_date = fields.Datetime.now() - timedelta(hours=1)
            self._run_cron()
            status.assert_not_called()
            move.facturat_checked_date = fields.Datetime.now() - timedelta(hours=7)
            self._run_cron()
            status.assert_called_once()

    def test_status_refresh(self):
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: _ok(p["numero"], estado="en_cola")):
            move = self._invoice()
            self._run_cron()
        self.assertEqual(move.facturat_state, "sent")
        rejected = dict(_ok(move.name, estado="rechazada"), mensaje_error="NIF del destinatario no censado", codigo_error="1104")
        with patch(CLIENT + ".invoice_status", return_value=rejected) as status:
            move.facturat_checked_date = fields.Datetime.now() - timedelta(hours=1)
            self._run_cron()
            status.assert_called_once_with(101)
        self.assertEqual(move.facturat_state, "error")
        self.assertIn("no censado", move.facturat_last_error)

    # --- payload ------------------------------------------------------------

    def test_breakdown_groups_rates_surcharge_and_exempt(self):
        a = "aaaa"
        lines = [
            (100.0, getattr(self, "iva21_%s" % a)),
            (50.0, getattr(self, "iva21_%s" % a)),
            (33.33, getattr(self, "iva10_%s" % a)),
            (200.0, getattr(self, "iva21_%s" % a) | getattr(self, "re52_%s" % a)),
            (80.0, getattr(self, "exento_%s" % a)),
            (-10.0, getattr(self, "iva21_%s" % a)),
        ]
        move = self._invoice(lines=lines, post=True)
        out = move._facturat_payload()["lineas"]
        by = {(l.get("iva"), l.get("recargo"), l.get("exencion")): l for l in out}
        self.assertEqual(by[("21.0", None, None)]["base"], "140.00")
        self.assertEqual(by[("21.0", None, None)]["cuota"], "29.40")
        self.assertEqual(by[("10.0", None, None)]["cuota"], "3.33")
        self.assertEqual(by[("21.0", "5.2", None)]["cuota_recargo"], "10.40")
        self.assertEqual(by[("0", None, "E2")]["base"], "80.00")
        total = sum(
            float(l["base"]) + float(l.get("cuota") or 0) + float(l.get("cuota_recargo") or 0) for l in out
        )
        self.assertAlmostEqual(total, move.amount_total, places=2)

    def test_credit_note_payload(self):
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: _ok(p["numero"])):
            invoice = self._invoice()
            self._run_cron()
        refund = self._invoice(move_type="out_refund", reversed_entry_id=invoice.id, post=True)
        payload = refund._facturat_payload()
        self.assertEqual(payload["tipo"], "R1")
        self.assertEqual(payload["tipo_rectificativa"], "I")
        self.assertEqual(payload["rectificada_numero"], invoice.name)
        self.assertEqual(payload["lineas"][0]["base"], "-100.00")
        self.assertEqual(payload["lineas"][0]["cuota"], "-21.00")
        self.company_a.facturat_refund_type = "R4"
        self.assertEqual(refund._facturat_payload()["tipo"], "R4")

    def test_credit_note_without_origin_is_an_error(self):
        with patch(CLIENT + ".send_invoice") as send:
            refund = self._invoice(move_type="out_refund")
            self._run_cron()
            send.assert_not_called()
        self.assertEqual(refund.facturat_state, "error")
        self.assertIn("not linked", refund.facturat_last_error)

    def test_simplified_invoice_and_its_refund(self):
        invoice = self._invoice(partner=self.consumer, post=True)
        payload = invoice._facturat_payload()
        self.assertEqual(payload["tipo"], "F2")
        self.assertNotIn("cliente", payload)
        refund = self._invoice(partner=self.consumer, move_type="out_refund", reversed_entry_id=invoice.id)
        self.assertEqual(refund._facturat_payload()["tipo"], "R5")

    def test_foreign_customer(self):
        fr = self.env["res.partner"].create({"name": "Client SARL", "vat": "FR23334175221", "country_id": self.env.ref("base.fr").id})
        fr.with_company(self.company_a).property_account_receivable_id = self.receivable_aaaa
        payload = self._invoice(partner=fr)._facturat_payload()
        self.assertEqual(payload["cliente"]["pais"], "FR")
        self.assertEqual(payload["cliente"]["tipo_id"], "02")
        self.assertEqual(payload["cliente"]["id_extranjero"], "FR23334175221")

    def test_foreign_customer_with_explicit_id_type(self):
        us = self.env["res.partner"].create(
            {"name": "Client Inc", "vat": "US123456789", "country_id": self.env.ref("base.us").id, "facturat_id_type": "04"}
        )
        us.with_company(self.company_a).property_account_receivable_id = self.receivable_aaaa
        payload = self._invoice(partner=us)._facturat_payload()
        self.assertEqual(payload["cliente"]["pais"], "US")
        self.assertEqual(payload["cliente"]["tipo_id"], "04")

    def test_type_can_be_chosen_per_invoice(self):
        invoice = self._invoice(post=False)
        invoice.facturat_type = "F2"
        invoice.action_post()
        self.assertEqual(invoice._facturat_payload()["tipo"], "F2")
        refund = self._invoice(move_type="out_refund", reversed_entry_id=invoice.id, post=False)
        refund.facturat_type = "R4"
        refund.action_post()
        self.assertEqual(refund._facturat_payload()["tipo"], "R4")
        wrong = self._invoice(post=False)
        wrong.facturat_type = "R1"
        sent = []
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: sent.append(p["numero"]) or _ok(p["numero"])):
            wrong.action_post()
            self._run_cron()
        self.assertNotIn(wrong.name, sent)
        self.assertEqual(wrong.facturat_state, "error")
        self.assertIn("corrective", wrong.facturat_last_error)

    # --- multi-company and permissions ----------------------------------------

    def test_each_company_uses_its_own_key(self):
        used = {}

        def fake_send(client, payload):
            used[payload["id_externo"]] = client._api_key
            return _ok(payload["numero"], remote_id=len(used))

        with patch(CLIENT + ".send_invoice", autospec=True, side_effect=fake_send):
            ma = self._invoice(company=self.company_a)
            mb = self._invoice(company=self.company_b)
            self._run_cron()
        self.assertEqual(used[ma._facturat_external_id()], KEY_A)
        self.assertEqual(used[mb._facturat_external_id()], KEY_B)
        self.assertEqual(ma.facturat_state, "accepted")
        self.assertEqual(mb.facturat_state, "accepted")

    def test_company_without_key_is_ignored(self):
        self.company_b.facturat_api_key = False
        with patch(CLIENT + ".send_invoice") as send:
            move = self._invoice(company=self.company_b)
            self._run_cron()
            send.assert_not_called()
        self.assertFalse(move.facturat_state)
        self.assertFalse(move.facturat_applies)

    def test_api_key_only_for_administrators(self):
        user = self.env["res.users"].create(
            {
                "name": "Contable",
                "login": "contable-facturat",
                "company_id": self.company_a.id,
                "company_ids": [(6, 0, [self.company_a.id])],
                "groups_id": [(6, 0, [self.env.ref("account.group_account_manager").id])],
            }
        )
        company = self.company_a.with_user(user)
        with self.assertRaises(AccessError):
            company.read(["facturat_api_key"])
        self.assertIn("facturat_url", company.read(["facturat_url"])[0])

    def test_log_rule_by_company(self):
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: _ok(p["numero"])):
            self._invoice(company=self.company_b)
            self._run_cron()
        user = self.env["res.users"].create(
            {
                "name": "Facturación A",
                "login": "fact-a",
                "company_id": self.company_a.id,
                "company_ids": [(6, 0, [self.company_a.id])],
                "groups_id": [(6, 0, [self.env.ref("account.group_account_invoice").id])],
            }
        )
        logs = self.env["facturat.log"].with_user(user).search([])
        self.assertFalse(logs.filtered(lambda l: l.company_id == self.company_b))

    def test_api_key_never_in_logs_or_messages(self):
        err = FacturatError("facturaT+ rejected the API key.", status=401, retry=False)
        with self.assertLogs("odoo.addons.facturat_verifactu", level=logging.DEBUG) as captured:
            logging.getLogger("odoo.addons.facturat_verifactu").debug("start")
            with patch(CLIENT + ".send_invoice", side_effect=err):
                move = self._invoice()
                self._run_cron()
            self._run_cron()
        text = "\n".join(captured.output)
        texts = text + " ".join(move.message_ids.mapped("body")) + (move.facturat_last_error or "") + " ".join(
            move.facturat_log_ids.mapped("message")
        )
        self.assertNotIn(KEY_A, texts)
        self.assertNotIn("secretoDeLaEmpresaA", texts)
        self.assertNotIn(KEY_A, repr(self.company_a._facturat_client()))

    def test_client_scrubs_key_from_server_errors(self):
        class FakeResponse:
            status_code = 422
            headers = {}
            text = "bad"

            def json(self):
                return {"detail": "clave %s inválida" % KEY_A}

        class FakeSession:
            def request(self, *args, **kwargs):
                assert kwargs["headers"]["Authorization"] == "Bearer " + KEY_A
                return FakeResponse()

        client = FacturatClient("https://facturat.test.example", KEY_A, session=FakeSession())
        with self.assertRaises(FacturatError) as ctx:
            client.send_invoice({})
        self.assertNotIn(KEY_A, str(ctx.exception))
        self.assertFalse(ctx.exception.retry)

        class DownSession:
            def request(self, *args, **kwargs):
                raise requests.ConnectionError("cannot connect with key %s" % KEY_A)

        with self.assertRaises(FacturatError) as ctx:
            FacturatClient("https://facturat.test.example", KEY_A, session=DownSession()).account()
        self.assertTrue(ctx.exception.retry)
        self.assertNotIn(KEY_A, str(ctx.exception))

    def test_client_refuses_plain_http(self):
        with self.assertRaises(FacturatError):
            FacturatClient("http://facturat.seredon.com", KEY_A)

    # --- other AEAT modules ---------------------------------------------------

    def test_conflicting_module_blocks_until_confirmed(self):
        with patch(
            "odoo.addons.facturat_verifactu.models.res_company.ResCompany._facturat_conflicting_modules",
            return_value=["l10n_es_edi_sii"],
        ), patch(CLIENT + ".send_invoice", side_effect=lambda p: _ok(p["numero"])) as send:
            move = self._invoice()
            self._run_cron()
            send.assert_not_called()
            self.assertEqual(move.facturat_state, "error")
            self.assertIn("l10n_es_edi_sii", move.facturat_last_error)
            self.company_a.facturat_conflict_ack = True
            move.action_facturat_send()
        self.assertEqual(move.facturat_state, "accepted")

    # --- draft, cancellation and settings --------------------------------------

    def test_registered_invoice_cannot_go_back_to_draft_until_cancelled(self):
        with patch(CLIENT + ".send_invoice", side_effect=lambda p: _ok(p["numero"])):
            move = self._invoice()
            self._run_cron()
        self.assertFalse(move.show_reset_to_draft_button)
        with self.assertRaises(UserError):
            move.button_draft()
        wizard = self.env["facturat.cancel.wizard"].with_context(default_move_id=move.id).create({"move_id": move.id})
        with self.assertRaises(UserError):
            wizard.action_confirm()  # not confirmed
        wizard.confirm = True
        with patch(CLIENT + ".cancel_invoice", return_value={"ok": True, "id": 7, "estado": "pendiente"}) as cancel:
            wizard.action_confirm()
            cancel.assert_called_once_with(101)
        self.assertEqual(move.facturat_state, "cancelled")
        self.assertTrue(move.show_reset_to_draft_button)
        move.button_draft()
        self.assertEqual(move.state, "draft")

    def test_test_connection(self):
        settings = self.env["res.config.settings"].with_company(self.company_a).create({})
        answer = {
            "ok": True,
            "cuenta": {"nombre": "Empresa A Odoo", "nif": "B00000001"},
            "modo_aeat": "dry_run",
            "empresas": [{"nif": "B00000001"}],
        }
        with patch(CLIENT + ".account", return_value=answer):
            action = settings.action_facturat_test_connection()
        self.assertEqual(action["params"]["type"], "success")
        self.assertIn("B00000001", action["params"]["message"])
        answer["empresas"] = [{"nif": "B99999999"}]
        with patch(CLIENT + ".account", return_value=answer):
            action = settings.action_facturat_test_connection()
        self.assertEqual(action["params"]["type"], "warning")
        with patch(CLIENT + ".account", side_effect=FacturatError("facturaT+ rejected the API key.", status=401)):
            action = settings.action_facturat_test_connection()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertNotIn(KEY_A, action["params"]["message"])
