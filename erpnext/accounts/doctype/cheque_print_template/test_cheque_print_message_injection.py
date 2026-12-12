# -*- coding: utf-8 -*-
# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
"""Cheque print message template-injection tests.

These tests fail while the vulnerability is present. They pass once an
Accounts User or Accounts Manager can no longer store a Cheque Print
Template message as executable Jinja in a Payment Entry Print Format, and
once a message that is stored is rendered as text.

Run from the repository root:

    pip install 'Jinja2==2.11.3' 'markupsafe==2.0.1'
    python erpnext/accounts/doctype/cheque_print_template/test_cheque_print_message_injection.py
"""
from __future__ import unicode_literals

import os
import sys
import types
import unittest

# Jinja2 2.11.3 is the version frappe pins in requirements.txt at the
# commit under test. markupsafe 2.0.1 keeps that Jinja importable on
# Python 3.12; it does not change SandboxedEnvironment evaluation.
import jinja2
from jinja2.sandbox import SandboxedEnvironment
from jinja2 import DebugUndefined


DATA_FIELD_MAX_LENGTH = 140  # frappe.database.database.Database.VARCHAR_LEN

READ_PAYLOAD = '{{ frappe.db.get_value("User","Administrator","email") }}'
WRITE_PAYLOAD = '{{ frappe.db.set_value("User","Administrator","enabled",0) }}'
SQL_PAYLOAD = '{{ frappe.db.sql("select name from tabUser") }}'
HTTP_GET_PAYLOAD = '{{ frappe.make_get_request("http://example.invalid/a") }}'
HTTP_POST_PAYLOAD = '{{ frappe.make_post_request("http://example.invalid/a") }}'
STATEMENT_PAYLOAD = '{% set x = frappe.db.set_value("User","Administrator","enabled",0) %}'

BENIGN_MESSAGE = "Acc. Payee"


def _repo_root():
	path = os.path.abspath(os.path.dirname(__file__))
	while True:
		if os.path.exists(os.path.join(path, "setup.py")) and os.path.isdir(os.path.join(path, "erpnext")):
			return path
		parent = os.path.dirname(path)
		if parent == path:
			raise RuntimeError("repository root not found")
		path = parent


class _dict(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


class PermissionError(Exception):
	pass


class ValidationError(Exception):
	pass


class DoesNotExistError(ValidationError):
	pass


class NamespaceDict(dict):
	"""Same attribute rules as frappe.utils.safe_exec.NamespaceDict."""

	def __getattr__(self, key):
		if key in self:
			return self[key]

		def default_function(*args, **kwargs):
			raise AttributeError("module has no attribute '{0}'".format(key))

		return default_function


SAVED = []
DB_WRITES = []
PERMISSION_CHECKS = []
JINJA_CALLS = []
TEMPLATES = {}
PRINT_FORMATS = {}
ROLES = {}


def _reset_state():
	del SAVED[:]
	del DB_WRITES[:]
	del PERMISSION_CHECKS[:]
	del JINJA_CALLS[:]
	TEMPLATES.clear()
	PRINT_FORMATS.clear()


def _roles_for(user):
	return set(ROLES.get(user) or [])


def has_permission(doctype=None, ptype="read", doc=None, user=None, verbose=False, throw=False):
	"""Print Format and Cheque Print Template permissions from their DocType JSON."""
	user = user or frappe.session.user
	roles = _roles_for(user)
	if doctype == "Print Format":
		# print_format.json permissions: System Manager only.
		allowed = "System Manager" in roles and ptype in (
			"read", "write", "create", "delete", "print", "email", "report", "share")
	elif doctype == "Cheque Print Template":
		# cheque_print_template.json: System Manager, Accounts Manager, Accounts User.
		allowed = bool(roles & {"System Manager", "Accounts Manager", "Accounts User"}) and ptype in (
			"read", "write", "create", "delete", "print", "email", "export", "report", "share")
	else:
		allowed = False
	PERMISSION_CHECKS.append((doctype, ptype, user, allowed))
	if throw and not allowed:
		raise PermissionError(doctype)
	return allowed


def only_for(roles, message=False):
	"""Production behavior of frappe.only_for. The in_test short-circuit is not used."""
	if not isinstance(roles, (tuple, list)):
		roles = (roles,)
	if not set(roles).intersection(_roles_for(frappe.session.user)):
		raise PermissionError(roles)


def throw(msg, exc=ValidationError, title=None, is_minimizable=None, wide=None, as_list=False):
	raise exc(msg)


class Document(object):
	"""save/insert permission behavior from frappe.model.document.Document."""

	def __init__(self, data=None):
		self.flags = _dict()
		self.doctype = None
		self.name = None
		self.__islocal = False
		if data:
			self.update(data)

	def update(self, data):
		for key, value in data.items():
			setattr(self, key, value)

	def get(self, key, default=None):
		return getattr(self, key, default)

	def save(self, *args, **kwargs):
		return self._save(*args, **kwargs)

	def _save(self, ignore_permissions=None, ignore_version=None):
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		if self.get("__islocal") or not self.get("name"):
			return self.insert()
		self.check_permission("write")
		self._record_saved()
		return self

	def insert(self, ignore_permissions=None, **kwargs):
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		self.check_permission("create")
		self.__islocal = False
		self._record_saved()
		return self

	def check_permission(self, permtype="read", permlevel=None):
		if self.flags.ignore_permissions:
			return True
		if not has_permission(self.doctype, permtype, self):
			raise PermissionError(self.doctype)
		return True

	def _record_saved(self):
		SAVED.append(self)
		if self.doctype == "Print Format" and self.name:
			PRINT_FORMATS[self.name] = self


def _db_exists(dt, dn=None, cache=False):
	if dt == "Print Format":
		return dn if dn in PRINT_FORMATS else None
	if dt == "Cheque Print Template":
		return dn if dn in TEMPLATES else None
	return None


def _db_set_value(dt, dn, field, val=None, **kwargs):
	DB_WRITES.append((dt, dn, field, val))
	return val


def _db_get_value(dt, dn, field, **kwargs):
	if dt == "Print Format" and dn in PRINT_FORMATS:
		return getattr(PRINT_FORMATS[dn], field, None)
	return None


def new_doc(doctype, parent_doc=None, parentfield=None, as_dict=False):
	return Document({"doctype": doctype, "__islocal": True})


def get_doc(doctype, name=None, **kwargs):
	# Document.load_from_db does not check permission before returning the doc.
	if isinstance(doctype, dict):
		return Document(doctype)
	if doctype == "Cheque Print Template":
		doc = TEMPLATES.get(name)
	elif doctype == "Print Format":
		doc = PRINT_FORMATS.get(name)
	else:
		doc = None
	if doc is None:
		raise DoesNotExistError(doctype)
	return doc


def _install_frappe_stub():
	global frappe
	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.getdate = lambda value=None, *args, **kwargs: value

	model_mod = types.ModuleType("frappe.model")
	document_mod = types.ModuleType("frappe.model.document")
	document_mod.Document = Document
	model_mod.document = document_mod

	frappe_mod = types.ModuleType("frappe")
	frappe_mod._dict = _dict
	frappe_mod.whitelist = lambda allow_guest=False, xss_safe=False, methods=None: (lambda fn: fn)
	frappe_mod._ = lambda message: message
	frappe_mod.PermissionError = PermissionError
	frappe_mod.ValidationError = ValidationError
	frappe_mod.DoesNotExistError = DoesNotExistError
	frappe_mod.throw = throw
	frappe_mod.only_for = only_for
	frappe_mod.has_permission = has_permission
	frappe_mod.get_doc = get_doc
	frappe_mod.new_doc = new_doc
	frappe_mod.utils = utils_mod
	frappe_mod.session = _dict(user="Guest")
	frappe_mod.flags = _dict()
	frappe_mod.local = _dict(flags=_dict())
	frappe_mod.db = _dict(exists=_db_exists, set_value=_db_set_value, get_value=_db_get_value)
	frappe_mod.model = model_mod

	sys.modules["frappe"] = frappe_mod
	sys.modules["frappe.utils"] = utils_mod
	sys.modules["frappe.model"] = model_mod
	sys.modules["frappe.model.document"] = document_mod
	frappe = frappe_mod


def _load_cheque_print_template():
	root = _repo_root()
	if root not in sys.path:
		sys.path.insert(0, root)
	_install_frappe_stub()
	import erpnext.accounts.doctype.cheque_print_template.cheque_print_template as module
	return module


MODULE = _load_cheque_print_template()
create_or_update_cheque_print_format = MODULE.create_or_update_cheque_print_format


def _set_user(user, roles):
	frappe.session.user = user
	ROLES[user] = list(roles)


def _cheque_template(name, message):
	data = dict(
		doctype="Cheque Print Template",
		name=name,
		bank_name=name,
		cheque_size="Regular",
		message_to_show=message,
		has_print_format=0,
	)
	for fieldname in (
		"starting_position_from_top_edge",
		"cheque_width", "cheque_height",
		"acc_pay_dist_from_top_edge", "acc_pay_dist_from_left_edge",
		"date_dist_from_top_edge", "date_dist_from_left_edge",
		"acc_no_dist_from_top_edge", "acc_no_dist_from_left_edge",
		"payer_name_from_top_edge", "payer_name_from_left_edge",
		"amt_in_words_from_top_edge", "amt_in_words_from_left_edge",
		"amt_in_word_width", "amt_in_words_line_spacing",
		"amt_in_figures_from_top_edge", "amt_in_figures_from_left_edge",
		"signatory_from_top_edge", "signatory_from_left_edge",
	):
		data[fieldname] = 1.0
	return _dict(data)


def _seed_template(name, message):
	TEMPLATES[name] = _cheque_template(name, message)


def _seed_print_format(name, html):
	PRINT_FORMATS[name] = Document({
		"doctype": "Print Format",
		"name": name,
		"html": html,
		"__islocal": False,
		"doc_type": "Payment Entry",
		"custom_format": 1,
		"print_format_type": "Jinja",
	})


def _read_sql(query, *args, **kwargs):
	# frappe.utils.safe_exec.read_sql allows only SELECT, then calls frappe.db.sql.
	if query.strip().split(None, 1)[0].lower() != "select":
		raise PermissionError("Only SELECT SQL allowed in scripting")
	JINJA_CALLS.append(("sql", query))
	return [("Administrator",)]


def _record(kind):
	def _call(*args, **kwargs):
		JINJA_CALLS.append((kind, args))
		return {"ok": True} if kind.startswith("http") else "called"

	return _call


def _jinja_frappe():
	"""Globals shaped like frappe.utils.safe_exec.get_safe_globals for print rendering."""
	return NamespaceDict(
		db=NamespaceDict(
			get_value=_record("get_value"),
			set_value=_record("set_value"),
			sql=_read_sql,
			get_list=_record("get_list"),
			get_all=_record("get_all"),
		),
		utils=NamespaceDict(
			formatdate=lambda *args, **kwargs: "2020-01-01",
			money_in_words=lambda *args, **kwargs: "one",
		),
		get_doc=_record("get_doc"),
		get_list=_record("get_list"),
		get_all=_record("get_all"),
		make_get_request=_record("http_get"),
		make_post_request=_record("http_post"),
		sendmail=_record("sendmail"),
	)


class _PaymentEntry(object):
	doctype = "Payment Entry"
	name = "ACC-PAY-2020-00001"
	reference_date = "2020-01-02"
	account_no = "000111"
	party_name = "Payee"
	base_paid_amount = 10
	base_received_amount = 0
	company = "Wind Power LLC"

	def get_formatted(self, fieldname, parent=None):
		return "10.00"


def render_print_format(html):
	"""Render stored Print Format HTML the way frappe.www.printview.get_rendered_template does.

	custom_format documents are compiled with jenv.from_string(print_format.html)
	and rendered with the sandboxed environment from frappe.utils.jinja.get_jenv.
	"""
	if jinja2.__version__ != "2.11.3":
		raise AssertionError("expected Jinja2 2.11.3, found {0}".format(jinja2.__version__))
	env = SandboxedEnvironment(undefined=DebugUndefined)
	env.globals["frappe"] = _jinja_frappe()
	template = env.from_string(html)
	return template.render({
		"doc": _PaymentEntry(),
		"meta": _dict(),
		"layout": [],
		"no_letterhead": 1,
		"trigger_print": 0,
		"letter_head": "",
		"footer": "",
		"print_settings": _dict(),
	}, filters={"len": len})


class TestChequePrintMessageInjection(unittest.TestCase):
	def setUp(self):
		_reset_state()
		for payload in (
			READ_PAYLOAD, WRITE_PAYLOAD, SQL_PAYLOAD,
			HTTP_GET_PAYLOAD, HTTP_POST_PAYLOAD, STATEMENT_PAYLOAD,
		):
			self.assertLessEqual(len(payload), DATA_FIELD_MAX_LENGTH)

	def _expect_denied(self, user, roles, template_name, message, existing_html=None):
		_set_user(user, roles)
		_seed_template(template_name, message)
		if existing_html is not None:
			_seed_print_format(template_name, existing_html)
			_seed_print_format("Other Bank", "OTHER")
		with self.assertRaises(PermissionError):
			create_or_update_cheque_print_format(template_name)
		self.assertEqual(SAVED, [])
		self.assertEqual(DB_WRITES, [])
		self.assertEqual(JINJA_CALLS, [])
		if existing_html is not None:
			self.assertEqual(PRINT_FORMATS[template_name].html, existing_html)
			self.assertEqual(PRINT_FORMATS["Other Bank"].html, "OTHER")
		else:
			self.assertNotIn(template_name, PRINT_FORMATS)

	def test_accounts_user_cannot_create_print_format_from_cheque_message(self):
		self._expect_denied(
			"accounts.user@example.com", ["Accounts User"],
			"Accounts User Bank", WRITE_PAYLOAD)

	def test_accounts_manager_cannot_create_print_format_from_cheque_message(self):
		self._expect_denied(
			"accounts.manager@example.com", ["Accounts Manager"],
			"Accounts Manager Bank", HTTP_POST_PAYLOAD)

	def test_accounts_user_cannot_update_existing_cheque_print_format(self):
		self._expect_denied(
			"accounts.user@example.com", ["Accounts User"],
			"Existing Bank", SQL_PAYLOAD, existing_html="ORIGINAL")

	def test_accounts_manager_cannot_update_existing_cheque_print_format(self):
		self._expect_denied(
			"accounts.manager@example.com", ["Accounts Manager"],
			"Existing Manager Bank", READ_PAYLOAD, existing_html="ORIGINAL")

	def test_system_manager_save_is_authorized_for_that_print_format(self):
		name = "Manager Bank"
		_set_user("manager@example.com", ["System Manager"])
		_seed_template(name, BENIGN_MESSAGE)
		create_or_update_cheque_print_format(name)
		self.assertEqual(len(SAVED), 1)
		saved = SAVED[0]
		self.assertEqual(saved.doctype, "Print Format")
		self.assertEqual(saved.name, name)
		self.assertFalse(saved.flags.ignore_permissions)
		self.assertTrue(any(
			doctype == "Print Format" and ptype in ("create", "write") and allowed
			and user == "manager@example.com"
			for doctype, ptype, user, allowed in PERMISSION_CHECKS
		))
		self.assertNotIn("Other Bank", [doc.name for doc in SAVED])

	def _render_as_system_manager(self, name, message, existing_html=None):
		_set_user("manager@example.com", ["System Manager"])
		_seed_template(name, message)
		if existing_html is not None:
			_seed_print_format(name, existing_html)
		create_or_update_cheque_print_format(name)
		self.assertIn(name, PRINT_FORMATS)
		self.assertEqual(PRINT_FORMATS[name].name, name)
		return render_print_format(PRINT_FORMATS[name].html)

	def _assert_message_is_text(self, name, message, marker, forbidden_kind, existing_html=None):
		html = self._render_as_system_manager(name, message, existing_html=existing_html)
		self.assertNotIn(
			forbidden_kind,
			[kind for kind, _args in JINJA_CALLS],
			msg="print rendering executed {0} from the cheque message".format(forbidden_kind),
		)
		self.assertIn(marker, html)

	def test_message_database_read_is_not_executed(self):
		self._assert_message_is_text("Read Bank", READ_PAYLOAD, "frappe.db.get_value", "get_value")

	def test_message_database_write_is_not_executed(self):
		self._assert_message_is_text("Write Bank", WRITE_PAYLOAD, "frappe.db.set_value", "set_value")

	def test_message_select_sql_is_not_executed(self):
		self._assert_message_is_text("SQL Bank", SQL_PAYLOAD, "select name from tabUser", "sql")

	def test_message_http_get_is_not_executed(self):
		self._assert_message_is_text("Get Bank", HTTP_GET_PAYLOAD, "example.invalid", "http_get")

	def test_message_http_post_is_not_executed(self):
		self._assert_message_is_text("Post Bank", HTTP_POST_PAYLOAD, "example.invalid", "http_post")

	def test_updated_message_statement_is_not_executed(self):
		"""The update branch must not run a Jinja statement planted in the message."""
		html = self._render_as_system_manager(
			"Update Bank", STATEMENT_PAYLOAD, existing_html="ORIGINAL")
		self.assertNotIn("set_value", [kind for kind, _args in JINJA_CALLS])
		self.assertIn("frappe.db.set_value", html)

	def test_benign_message_still_renders_as_text(self):
		html = self._render_as_system_manager("Benign Bank", BENIGN_MESSAGE)
		self.assertIn(BENIGN_MESSAGE, html)
		self.assertEqual(JINJA_CALLS, [])


if __name__ == "__main__":
	unittest.main()
