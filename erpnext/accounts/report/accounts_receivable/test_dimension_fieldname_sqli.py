# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Accounting dimension field names must not change report SQL.

These tests fail while an accounting dimension field name is formatted into a
GL or invoice query. They pass once an unsafe field name is rejected and is
not interpolated into SQL.

Run (MariaDB reachable on the local socket, database sqli_dim_test):

    python3 erpnext/accounts/report/accounts_receivable/test_dimension_fieldname_sqli.py
"""

from __future__ import unicode_literals

import datetime
import importlib.util
import os
import re
import sys
import types
import unittest

import pymysql


SECRET = "PAYROLL-SECRET-MARKER"
DIRECT_PAYLOAD = "1 union select 1,2,3,4,5,6,7,8,9,10,11,secret,0,0 from tabS#"
# scrub() only rewrites spaces and hyphens, then lowercases. Comment whitespace
# keeps the UNION, and information_schema is a lowercase table name that survives.
LABEL_PAYLOAD = "1/**/UNION/**/SELECT/**/1,2,3,4,5,6,7,8,9,10,11,table_name,0,0/**/FROM/**/information_schema.tables#"
SAFE_FIELD = "department"
SOCKET = os.environ.get("ERPNEXT_TEST_MYSQL_SOCKET", "/run/mysqld/mysqld.sock")
DB_NAME = os.environ.get("ERPNEXT_TEST_MYSQL_DATABASE", "sqli_dim_test")
DB_USER = os.environ.get("ERPNEXT_TEST_MYSQL_USER", "ubuntu")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))

QUERIES = []
ROWS = []
ENQUEUED = []
CUSTOM_FIELDS = []
DIMENSIONS = []
CONNECTION = None


def scrub(txt):
	# frappe/__init__.py scrub at frappe 1d628d0a13999c9c444fa9f5d2e2014e76d73237
	return txt.replace(" ", "_").replace("-", "_").lower()


def unscrub(txt):
	return txt.replace("_", " ").replace("-", " ").title()


def cstr(value, encoding="utf-8"):
	if value is None:
		return ""
	if isinstance(value, bytes):
		return value.decode(encoding, errors="replace")
	return str(value)


def flt(value, precision=None):
	try:
		number = float(value)
	except Exception:
		number = 0.0
	return number


def cint(value):
	try:
		return int(float(value))
	except Exception:
		return 0


def getdate(value=None):
	if value is None or value == "":
		return datetime.date.today()
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	return datetime.date.fromisoformat(cstr(value)[:10])


def nowdate():
	return datetime.date.today().isoformat()


def _(message, *args, **kwargs):
	return message


class FDict(dict):
	def __getattr__(self, key):
		ret = self.get(key)
		if not ret and key.startswith("__"):
			raise AttributeError(key)
		return ret

	def __setattr__(self, key, value):
		self[key] = value


class ValidationError(Exception):
	pass


class PermissionError(Exception):
	pass


def throw(message, exc=None, title=None, is_minimizable=None, wide=None, as_list=False):
	raise (exc or ValidationError)(message)


def whitelist(*args, **kwargs):
	def decorator(fn):
		return fn

	if len(args) == 1 and callable(args[0]) and not kwargs:
		return args[0]
	return decorator


def enqueue(*args, **kwargs):
	ENQUEUED.append((args, kwargs))
	return None


def create_custom_field(doctype, df, ignore_validate=False):
	CUSTOM_FIELDS.append((doctype, dict(df)))
	raise AssertionError("custom field created for an accounting dimension")


def build_match_conditions(doctype, user=None):
	return ""


def get_currency(filters):
	return {}


def convert_to_presentation_currency(gl_entries, currency_map, company):
	return gl_entries


def get_account_currency(account, company=None):
	return "USD"


def get_fiscal_year(*args, **kwargs):
	return ("2020-2021", datetime.date(2020, 4, 1), datetime.date(2021, 3, 31))


def get_currency_precision():
	return 2


class Document(object):
	def __init__(self, *args, **kwargs):
		self.flags = FDict()
		self.doctype = None

	def is_new(self):
		return True

	def get(self, key, default=None):
		return getattr(self, key, default)


class Database(object):
	"""frappe.database.Database.sql at frappe 1d628d0, MariaDB cursor.execute."""

	VARCHAR_LEN = 140

	def __init__(self, connection):
		self.connection = connection
		self._cursor = connection.cursor()

	def sql(self, query, values=(), as_dict=0, as_list=0, formatted=0, debug=0,
		ignore_ddl=0, as_utf8=0, auto_commit=0, update=None, explain=False):
		if re.search(r"ifnull\(", query, flags=re.IGNORECASE):
			query = re.sub(r"ifnull\(", "coalesce(", query, flags=re.IGNORECASE)
		QUERIES.append(query)
		if values != ():
			if isinstance(values, dict):
				values = dict(values)
			if not isinstance(values, (dict, tuple, list)):
				values = (values,)
			self._cursor.execute(query, values)
		else:
			self._cursor.execute(query)
		if not self._cursor.description:
			return ()
		fetched = self._cursor.fetchall()
		if as_dict:
			columns = [d[0] for d in self._cursor.description]
			fetched = [FDict(zip(columns, row)) for row in fetched]
		ROWS.extend(fetched)
		return fetched

	def sql_list(self, query, values=(), debug=False):
		return [row[0] for row in self.sql(query, values, debug=debug)]

	@staticmethod
	def escape(s, percent=True):
		s = cstr(pymysql.converters.escape_string(cstr(s))).replace("`", "\\`")
		if percent:
			s = s.replace("%", "%%")
		return "'" + s + "'"

	def get_value(self, doctype, filters=None, fieldname="name", ignore=None, as_dict=False,
		debug=False, order_by=None, cache=False, for_update=False):
		if doctype == "Account":
			return "Expense Account"
		return None

	def get_single_value(self, doctype, fieldname):
		return None

	def exists(self, *args, **kwargs):
		return None


def get_all(doctype, fields=None, filters=None, **kwargs):
	if doctype == "Accounting Dimension":
		return list(DIMENSIONS)
	return []


def get_cached_value(doctype, name, fieldname, as_dict=False):
	return 0


def install_stubs():
	frappe = types.ModuleType("frappe")
	frappe._dict = FDict
	frappe.whitelist = whitelist
	frappe.throw = throw
	frappe.enqueue = enqueue
	frappe._ = _
	frappe.scrub = scrub
	frappe.unscrub = unscrub
	frappe.get_all = get_all
	frappe.get_cached_value = get_cached_value
	frappe.flags = FDict(in_test=False)
	frappe.local = FDict()
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError
	frappe.db = Database(CONNECTION)
	frappe.session = FDict(user="accounts.manager@example.com")

	utils = types.ModuleType("frappe.utils")
	utils.__path__ = []
	utils.getdate = getdate
	utils.nowdate = nowdate
	utils.flt = flt
	utils.cint = cint
	utils.cstr = cstr
	utils.formatdate = cstr
	utils.now = lambda: datetime.datetime.now()
	utils.time_diff_in_seconds = lambda a, b: 0
	utils.get_first_day = lambda value: getdate(value)
	utils.add_months = lambda value, months: getdate(value)
	utils.add_days = lambda value, days: getdate(value)
	utils.get_last_day = lambda value: getdate(value)
	utils.fmt_money = lambda value, *args, **kwargs: cstr(value)
	frappe.utils = utils

	jobs = types.ModuleType("frappe.utils.background_jobs")
	jobs.enqueue = enqueue
	model = types.ModuleType("frappe.model")
	model.__path__ = []
	model.core_doctypes_list = (
		"DocType", "DocField", "DocPerm", "DocType Action", "DocType Link", "User",
		"Role", "Has Role", "Page", "Module Def", "Print Format", "Report",
		"Customize Form", "Customize Form Field", "Property Setter", "Custom Field",
		"Custom Script",
	)
	model_document = types.ModuleType("frappe.model.document")
	model_document.Document = Document
	model_meta = types.ModuleType("frappe.model.meta")
	model_meta.get_field_precision = lambda df, currency=None: 2
	model_naming = types.ModuleType("frappe.model.naming")
	model_naming.make_autoname = lambda name: name
	custom_field_mod = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
	custom_field_mod.create_custom_field = create_custom_field
	reportview = types.ModuleType("frappe.desk.reportview")
	reportview.build_match_conditions = build_match_conditions
	defaults = types.ModuleType("frappe.defaults")

	def bold(text):
		return cstr(text)

	frappe.bold = bold
	frappe.msgprint = lambda *args, **kwargs: None

	for name, module in {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.utils.background_jobs": jobs,
		"frappe.model": model,
		"frappe.model.document": model_document,
		"frappe.model.meta": model_meta,
		"frappe.model.naming": model_naming,
		"frappe.custom": types.ModuleType("frappe.custom"),
		"frappe.custom.doctype": types.ModuleType("frappe.custom.doctype"),
		"frappe.custom.doctype.custom_field": types.ModuleType("frappe.custom.doctype.custom_field"),
		"frappe.custom.doctype.custom_field.custom_field": custom_field_mod,
		"frappe.desk": types.ModuleType("frappe.desk"),
		"frappe.desk.reportview": reportview,
		"frappe.defaults": defaults,
	}.items():
		sys.modules[name] = module

	six = types.ModuleType("six")
	six.iteritems = lambda mapping: getattr(mapping, "items")()
	six.itervalues = lambda mapping: getattr(mapping, "values")()
	six.string_types = (str,)
	sys.modules["six"] = six

	past_builtins = types.ModuleType("past.builtins")
	past_builtins.cmp = lambda a, b: (a > b) - (a < b)
	past = types.ModuleType("past")
	past.builtins = past_builtins
	sys.modules["past"] = past
	sys.modules["past.builtins"] = past_builtins

	erpnext = types.ModuleType("erpnext")
	erpnext.__path__ = [os.path.join(ROOT, "erpnext")]
	erpnext.get_company_currency = lambda company=None: "USD"
	erpnext.get_default_company = lambda: "Company A"
	sys.modules["erpnext"] = erpnext

	def ensure(name):
		if name not in sys.modules:
			module = types.ModuleType(name)
			module.__path__ = []
			module.__package__ = name
			sys.modules[name] = module
		return sys.modules[name]

	for name in (
		"erpnext.accounts",
		"erpnext.accounts.doctype",
		"erpnext.accounts.doctype.accounting_dimension",
		"erpnext.accounts.report",
		"erpnext.accounts.report.accounts_receivable",
		"erpnext.accounts.report.accounts_payable",
		"erpnext.accounts.report.general_ledger",
		"erpnext.accounts.report.financial_statements",
		"erpnext.accounts.report.sales_register",
		"erpnext.accounts.report.purchase_register",
		"erpnext.accounts.report.trial_balance",
		"erpnext.accounts.report.utils",
		"erpnext.accounts.doctype.budget",
		"erpnext.accounts.doctype.period_closing_voucher",
		"erpnext.controllers",
	):
		ensure(name)

	utils_mod = sys.modules["erpnext.accounts.utils"] = types.ModuleType("erpnext.accounts.utils")
	utils_mod.get_currency_precision = get_currency_precision
	utils_mod.get_fiscal_year = get_fiscal_year
	utils_mod.get_account_currency = get_account_currency
	report_utils = sys.modules["erpnext.accounts.report.utils"]
	report_utils.get_currency = get_currency
	report_utils.convert_to_presentation_currency = convert_to_presentation_currency
	controllers = sys.modules["erpnext.controllers.accounts_controller"] = types.ModuleType(
		"erpnext.controllers.accounts_controller")
	controllers.AccountsController = Document


def load_module(qualified_name, relative_path):
	path = os.path.join(ROOT, relative_path)
	spec = importlib.util.spec_from_file_location(qualified_name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[qualified_name] = module
	spec.loader.exec_module(module)
	return module


def contains_secret(value):
	if isinstance(value, dict):
		return any(contains_secret(item) for item in value.values())
	if isinstance(value, (list, tuple)):
		return any(contains_secret(item) for item in value)
	return value is not None and SECRET in str(value)


class Dimension(object):
	def __init__(self, names):
		self._names = list(names)
		self._reads = 0
		self.document_type = "Department"
		self.label = "Department"
		self.disabled = 0

	@property
	def fieldname(self):
		index = min(self._reads, len(self._names) - 1)
		self._reads += 1
		return self._names[index]


def use_dimensions(*names):
	del DIMENSIONS[:]
	DIMENSIONS.append(Dimension(names))


def report_filters(**extra):
	data = {
		"company": "Company A",
		"report_date": "2021-02-12",
		"from_date": "2020-04-01",
		"to_date": "2021-02-12",
		"party_type": "Customer",
		"finance_book": "",
		"include_dimensions": 1,
		"fiscal_year": "2020-2021",
		"year_start_date": "2020-04-01",
		"show_unclosed_fy_pl_balances": 1,
		"with_period_closing_entry": 1,
		SAFE_FIELD: ["Stores"],
		DIRECT_PAYLOAD: ["marker-value"],
		scrub(LABEL_PAYLOAD): ["marker-value"],
	}
	data.update(extra)
	return FDict(data)


class DimensionFieldNameSQLInjectionTest(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		global CONNECTION
		CONNECTION = pymysql.connect(
			user=DB_USER,
			unix_socket=SOCKET,
			database=DB_NAME,
			autocommit=True,
		)
		install_stubs()
		cls.dimension = load_module(
			"erpnext.accounts.doctype.accounting_dimension.accounting_dimension",
			"erpnext/accounts/doctype/accounting_dimension/accounting_dimension.py",
		)
		cls.receivable = load_module(
			"erpnext.accounts.report.accounts_receivable.accounts_receivable",
			"erpnext/accounts/report/accounts_receivable/accounts_receivable.py",
		)
		cls.payable = load_module(
			"erpnext.accounts.report.accounts_payable.accounts_payable",
			"erpnext/accounts/report/accounts_payable/accounts_payable.py",
		)
		cls.statements = load_module(
			"erpnext.accounts.report.financial_statements",
			"erpnext/accounts/report/financial_statements.py",
		)
		cls.ledger = load_module(
			"erpnext.accounts.report.general_ledger.general_ledger",
			"erpnext/accounts/report/general_ledger/general_ledger.py",
		)
		cls.sales = load_module(
			"erpnext.accounts.report.sales_register.sales_register",
			"erpnext/accounts/report/sales_register/sales_register.py",
		)
		cls.purchase = load_module(
			"erpnext.accounts.report.purchase_register.purchase_register",
			"erpnext/accounts/report/purchase_register/purchase_register.py",
		)
		cls.trial = load_module(
			"erpnext.accounts.report.trial_balance.trial_balance",
			"erpnext/accounts/report/trial_balance/trial_balance.py",
		)
		cls.budget = load_module(
			"erpnext.accounts.doctype.budget.budget",
			"erpnext/accounts/doctype/budget/budget.py",
		)
		cls.closing = load_module(
			"erpnext.accounts.doctype.period_closing_voucher.period_closing_voucher",
			"erpnext/accounts/doctype/period_closing_voucher/period_closing_voucher.py",
		)
		cls._prepare_schema()

	@classmethod
	def _prepare_schema(cls):
		cursor = CONNECTION.cursor()
		cursor.execute("DROP TABLE IF EXISTS `tabGL Entry`")
		cursor.execute("DROP TABLE IF EXISTS tabS")
		cursor.execute("DROP TABLE IF EXISTS tabAccount")
		cursor.execute("DROP TABLE IF EXISTS `tabSales Invoice`")
		cursor.execute("DROP TABLE IF EXISTS `tabPurchase Invoice`")
		cursor.execute("DROP TABLE IF EXISTS tabBudget")
		cursor.execute("DROP TABLE IF EXISTS `tabBudget Account`")
		cursor.execute("DROP TABLE IF EXISTS `tabAccounting Dimension`")
		cursor.execute("DROP TABLE IF EXISTS `tabAccounting Dimension Detail`")
		cursor.execute("""
			CREATE TABLE `tabGL Entry` (
				name varchar(140), posting_date date, account varchar(140),
				party_type varchar(140), party varchar(140), voucher_type varchar(140),
				voucher_no varchar(140), cost_center varchar(140),
				against_voucher_type varchar(140), against_voucher varchar(140),
				account_currency varchar(140), remarks varchar(140),
				debit decimal(21,9), credit decimal(21,9),
				debit_in_account_currency decimal(21,9),
				credit_in_account_currency decimal(21,9),
				docstatus int, company varchar(140), department varchar(140),
				is_cancelled int, is_opening varchar(10), finance_book varchar(140),
				fiscal_year varchar(140), creation datetime, project varchar(140),
				against varchar(140)
			)
		""")
		cursor.execute("""
			CREATE TABLE tabS (
				name varchar(140), posting_date varchar(140), account varchar(140),
				party_type varchar(140), party varchar(140), voucher_type varchar(140),
				voucher_no varchar(140), secret varchar(140)
			)
		""")
		cursor.execute("""
			CREATE TABLE tabAccount (
				name varchar(140), report_type varchar(140), company varchar(140),
				lft int, rgt int, docstatus int, root_type varchar(140),
				account_currency varchar(140), is_group int
			)
		""")
		cursor.execute("""
			CREATE TABLE `tabSales Invoice` (
				name varchar(140), posting_date date, debit_to varchar(140),
				project varchar(140), customer varchar(140), customer_name varchar(140),
				owner varchar(140), remarks varchar(140), territory varchar(140),
				tax_id varchar(140), customer_group varchar(140),
				base_net_total decimal(21,9), base_grand_total decimal(21,9),
				base_rounded_total decimal(21,9), outstanding_amount decimal(21,9),
				is_internal_customer int, represents_company varchar(140),
				company varchar(140), docstatus int
			)
		""")
		cursor.execute("""
			CREATE TABLE `tabPurchase Invoice` (
				name varchar(140), posting_date date, credit_to varchar(140),
				supplier varchar(140), supplier_name varchar(140), tax_id varchar(140),
				bill_no varchar(140), bill_date date, remarks varchar(140),
				base_net_total decimal(21,9), base_grand_total decimal(21,9),
				outstanding_amount decimal(21,9), mode_of_payment varchar(140),
				company varchar(140), docstatus int
			)
		""")
		cursor.execute("""
			CREATE TABLE tabBudget (
				name varchar(140), fiscal_year varchar(140), docstatus int,
				project varchar(140), cost_center varchar(140),
				monthly_distribution varchar(140),
				applicable_on_material_request int,
				applicable_on_purchase_order int,
				applicable_on_booking_actual_expenses int,
				action_if_annual_budget_exceeded varchar(140),
				action_if_accumulated_monthly_budget_exceeded varchar(140),
				action_if_annual_budget_exceeded_on_mr varchar(140),
				action_if_accumulated_monthly_budget_exceeded_on_mr varchar(140),
				action_if_annual_budget_exceeded_on_po varchar(140),
				action_if_accumulated_monthly_budget_exceeded_on_po varchar(140)
			)
		""")
		cursor.execute("""
			CREATE TABLE `tabBudget Account` (
				parent varchar(140), account varchar(140), budget_amount decimal(21,9)
			)
		""")
		cursor.execute("""
			CREATE TABLE `tabAccounting Dimension` (
				name varchar(140), label varchar(140), fieldname varchar(255),
				document_type varchar(140), disabled int
			)
		""")
		cursor.execute("""
			CREATE TABLE `tabAccounting Dimension Detail` (
				parent varchar(140), company varchar(140), default_dimension varchar(140),
				fieldname varchar(140)
			)
		""")
		cursor.execute(
			"""INSERT INTO `tabGL Entry`
			(name, posting_date, account, party_type, party, voucher_type, voucher_no,
			 docstatus, company, department, debit, credit, is_cancelled, remarks)
			VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
			("GLE-1", "2020-01-15", "Debtors", "Customer", "Cust", "Sales Invoice",
			 "SINV-1", 1, "Company A", "Stores", 10, 0, 0, "invoice"),
		)
		cursor.execute(
			"INSERT INTO tabS (name, posting_date, account, party_type, party, voucher_type, voucher_no, secret) "
			"VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
			(SECRET, "2020-01-01", "secret", "Employee", "secret", "Salary Slip", "SS-1", SECRET),
		)
		cursor.execute(
			"INSERT INTO tabAccount (name, report_type, company, lft, rgt, docstatus, root_type, account_currency) "
			"VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
			("Debtors", "Balance Sheet", "Company A", 1, 2, 0, "Asset", "USD"),
		)
		cursor.close()

	def setUp(self):
		del QUERIES[:]
		del ROWS[:]
		del ENQUEUED[:]
		del CUSTOM_FIELDS[:]
		use_dimensions(DIRECT_PAYLOAD)

	def assert_fieldname_not_executed(self, callback, unsafe_names):
		del QUERIES[:]
		del ROWS[:]
		error = None
		try:
			callback()
		except Exception as exc:
			error = exc
		leaked_query = False
		for query in QUERIES:
			for name in unsafe_names:
				if name and name in query:
					leaked_query = True
		leaked_rows = any(contains_secret(row) for row in ROWS)
		if leaked_query or leaked_rows:
			self.fail(
				"Accounting dimension field name changed the report query or returned {0} from another table.\n{1}".format(
					SECRET, "\n".join(QUERIES))
			)
		if error is not None and QUERIES:
			raise error

	def _receivable_entries(self, party_type):
		filters = report_filters()
		report = self.receivable.ReceivablePayableReport(filters)
		report.party_type = party_type
		report.get_gl_entries()

	def test_safe_dimension_still_filters_receivables(self):
		use_dimensions(SAFE_FIELD)
		self._receivable_entries("Customer")
		names = [row.get("name") for row in ROWS]
		self.assertIn("GLE-1", names)
		self.assertFalse(any(contains_secret(row) for row in ROWS))

	def test_accounts_receivable_does_not_return_rows_from_other_tables(self):
		use_dimensions(DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self._receivable_entries("Customer"),
			[DIRECT_PAYLOAD],
		)

	def test_accounts_payable_uses_the_same_gl_filter(self):
		# Accounts Payable's execute() calls ReceivablePayableReport.run().
		self.assertIs(self.payable.ReceivablePayableReport, self.receivable.ReceivablePayableReport)
		use_dimensions(DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self._receivable_entries("Supplier"),
			[DIRECT_PAYLOAD],
		)

	def test_receivable_filter_checks_the_field_name_it_interpolates(self):
		# First read is a safe identifier. A later read of the same field is not.
		use_dimensions(SAFE_FIELD, DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self._receivable_entries("Customer"),
			[DIRECT_PAYLOAD],
		)

	def test_label_scrub_is_not_sufficient_for_the_receivable_query(self):
		doc = self._new_dimension(label=LABEL_PAYLOAD, fieldname=None)
		try:
			doc.before_insert()
		except Exception:
			self.assertFalse(ENQUEUED)
			self.assertFalse(CUSTOM_FIELDS)
			return
		scrubbed = doc.fieldname
		self.assertTrue(scrubbed)
		use_dimensions(scrubbed)
		filters = report_filters()
		filters[scrubbed] = ["marker-value"]
		def run():
			report = self.receivable.ReceivablePayableReport(filters)
			report.party_type = "Customer"
			report.get_gl_entries()
		self.assert_fieldname_not_executed(run, [scrubbed])

	def test_hidden_fieldname_rejected_before_custom_fields(self):
		self._assert_save_rejected(label="Branch", fieldname=DIRECT_PAYLOAD)

	def test_label_derived_fieldname_rejected_before_custom_fields(self):
		self._assert_save_rejected(label=LABEL_PAYLOAD, fieldname=None)

	def test_general_ledger_does_not_select_or_filter_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		filters = report_filters()
		def run():
			dimensions = self.dimension.get_accounting_dimensions()
			self.ledger.get_gl_entries(filters, dimensions)
		self.assert_fieldname_not_executed(run, [DIRECT_PAYLOAD])

	def test_general_ledger_where_checks_the_field_name_it_interpolates(self):
		use_dimensions(SAFE_FIELD, DIRECT_PAYLOAD)
		filters = report_filters()
		def run():
			dimensions = self.dimension.get_accounting_dimensions()
			self.ledger.get_gl_entries(filters, dimensions)
		self.assert_fieldname_not_executed(run, [DIRECT_PAYLOAD])

	def test_financial_statements_do_not_interpolate_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		filters = report_filters()
		def run():
			self.statements.set_gl_entries_by_account(
				"Company A", "2020-04-01", "2021-02-12", 1, 2, filters, {}, False)
		self.assert_fieldname_not_executed(run, [DIRECT_PAYLOAD])

	def test_financial_statements_check_the_field_name_they_interpolate(self):
		use_dimensions(SAFE_FIELD, DIRECT_PAYLOAD)
		filters = report_filters()
		def run():
			self.statements.set_gl_entries_by_account(
				"Company A", "2020-04-01", "2021-02-12", 1, 2, filters, {}, False)
		self.assert_fieldname_not_executed(run, [DIRECT_PAYLOAD])

	def test_sales_register_does_not_interpolate_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self.sales.get_invoices(report_filters(), None),
			[DIRECT_PAYLOAD],
		)

	def test_sales_register_checks_the_field_name_it_interpolates(self):
		use_dimensions(SAFE_FIELD, DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self.sales.get_invoices(report_filters(), None),
			[DIRECT_PAYLOAD],
		)

	def test_purchase_register_does_not_interpolate_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self.purchase.get_invoices(report_filters(), None),
			[DIRECT_PAYLOAD],
		)

	def test_purchase_register_checks_the_field_name_it_interpolates(self):
		use_dimensions(SAFE_FIELD, DIRECT_PAYLOAD)
		self.assert_fieldname_not_executed(
			lambda: self.purchase.get_invoices(report_filters(), None),
			[DIRECT_PAYLOAD],
		)

	def test_trial_balance_does_not_interpolate_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		filters = report_filters()
		self.assert_fieldname_not_executed(
			lambda: self.trial.get_rootwise_opening_balances(filters, "Balance Sheet"),
			[DIRECT_PAYLOAD],
		)

	def test_trial_balance_checks_the_field_name_it_interpolates(self):
		use_dimensions(SAFE_FIELD, DIRECT_PAYLOAD)
		filters = report_filters()
		self.assert_fieldname_not_executed(
			lambda: self.trial.get_rootwise_opening_balances(filters, "Balance Sheet"),
			[DIRECT_PAYLOAD],
		)

	def test_budget_validation_does_not_interpolate_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		args = {
			"company": "Company A",
			"fiscal_year": "2020-2021",
			"account": "Expense - CA",
			"cost_center": "Main - CA",
			"posting_date": "2020-06-01",
			DIRECT_PAYLOAD: "marker-value",
		}
		self.assert_fieldname_not_executed(
			lambda: self.budget.validate_expense_against_budget(args),
			[DIRECT_PAYLOAD],
		)

	def test_period_closing_does_not_interpolate_unsafe_field_names(self):
		use_dimensions(DIRECT_PAYLOAD)
		voucher = self.closing.PeriodClosingVoucher.__new__(self.closing.PeriodClosingVoucher)
		voucher.company = "Company A"
		voucher.posting_date = "2021-02-12"
		voucher.fiscal_year = "2020-2021"
		voucher.get = lambda key, default=None: "2020-04-01" if key == "year_start_date" else default
		self.assert_fieldname_not_executed(voucher.make_gl_entries, [DIRECT_PAYLOAD])

	def _new_dimension(self, label, fieldname):
		doc = self.dimension.AccountingDimension.__new__(self.dimension.AccountingDimension)
		doc.label = label
		doc.fieldname = fieldname
		doc.document_type = "Department"
		doc.flags = FDict()
		doc.disabled = 0
		return doc

	def _assert_save_rejected(self, label, fieldname):
		doc = self._new_dimension(label, fieldname)
		rejected = False
		try:
			# Document.insert order: before_insert, validate, db_insert, after_insert.
			doc.before_insert()
			doc.validate()
			doc.after_insert()
		except AssertionError:
			raise
		except Exception:
			rejected = True
		self.assertTrue(rejected, "unsafe accounting dimension field name was accepted")
		self.assertFalse(ENQUEUED, "dimension job was queued before the field name was rejected")
		self.assertFalse(CUSTOM_FIELDS, "custom field was created before the field name was rejected")


if __name__ == "__main__":
	unittest.main()
