# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Cost center names must not be pasted into the receivable and payable SQL.

These tests fail while a cost center name can close the double-quoted IN list
in ReceivablePayableReport.get_gl_entries and add a UNION row. They pass once
every name is bound as a query parameter.

Run (MariaDB listening on the local socket, database user with create rights).
The file is executed directly so the package import does not load Frappe first:

    python3 erpnext/accounts/report/accounts_receivable/test_cost_center_name_injection.py
"""

from __future__ import unicode_literals

import ast
import datetime
import getpass
import importlib.util
import math
import os
import re
import sys
import unittest
from types import ModuleType

import pymysql
from pymysql.constants import FIELD_TYPE
from pymysql.converters import conversions
from six import string_types


# frappe/model/naming.py validate_name at 1d628d0a13999c9c444fa9f5d2e2014e76d73237
VALIDATE_NAME_SOURCE = '''
def validate_name(doctype, name, case=None, merge=False):
	if not name:
		frappe.throw(_("No Name Specified for {0}").format(doctype))
	if name.startswith("New "+doctype):
		frappe.throw(_("There were some errors setting the name, please contact the administrator"), frappe.NameError)
	if case == "Title Case":
		name = name.title()
	if case == "UPPER CASE":
		name = name.upper()
	name = name.strip()

	if not frappe.get_meta(doctype).get("issingle") and (doctype == name) and (name != "DocType"):
		frappe.throw(_("Name of {0} cannot be {1}").format(doctype, name), frappe.NameError)

	special_characters = "<>"
	if re.findall("[{0}]+".format(special_characters), name):
		message = ", ".join("'{0}'".format(c) for c in special_characters)
		frappe.throw(_("Name cannot contain special characters like {0}").format(message), frappe.NameError)

	return name
'''

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
SENTINEL = "SENTINEL_NOT_A_SECRET"
COMPANY = "Test Co"
COMPANY_ABBR = "A"
REPORT_DATE = "2020-06-01"
PAYABLE_ACCOUNT = "Creditors - A"
RECEIVABLE_ACCOUNT = "Debtors - A"
QUOTED_TITLE = 'O"Brien'
OTHER_TITLE = "Other"
VISIBLE_PARTY = "Visible Supplier"
OTHER_PARTY = "Other Supplier"

# Breaks out of: cost_center in ("<name>")
# The company suffix is " - A", so a trailing # comments out that suffix and
# the rest of the statement. 14 expressions match the GL select list.
INJECTION_TITLE = (
	'")UNION SELECT \'x\',\'2020-01-01\',0,0,'
	'(SELECT `password` FROM `__Auth` LIMIT 1),'
	'0,0,0,0,0,0,0,0,1#'
)


def _exec_function(path, name, globs):
	"""Execute one function from a source file so the test runs that source."""
	with open(path, "r") as handle:
		source = handle.read()
	module = ast.parse(source)
	for node in module.body:
		if isinstance(node, ast.FunctionDef) and node.name == name:
			segment = ast.get_source_segment(source, node)
			exec(compile(segment, path, "exec"), globs)
			return globs[name]
	raise RuntimeError("function {0} not found in {1}".format(name, path))


class _dict(dict):
	"""Same attribute access as frappe._dict (frappe/__init__.py)."""

	def __getattr__(self, key):
		ret = self.get(key)
		if not ret and key.startswith("__"):
			raise AttributeError()
		return ret

	def __setattr__(self, key, value):
		self[key] = value

	def update(self, d):
		super(_dict, self).update(d)
		return self

	def copy(self):
		return _dict(dict(self).copy())


def _identity(msg, *args, **kwargs):
	return msg


def _scrub(txt):
	return txt.replace(" ", "_").replace("-", "_").lower()


def _cint(s):
	try:
		num = int(float(s))
	except Exception:
		num = 0
	return num


def _rounded(num, precision=0):
	precision = _cint(precision)
	multiplier = 10 ** precision
	num = round(num * multiplier if precision else num, 8)
	floor_num = math.floor(num)
	decimal_part = num - floor_num
	if not precision and decimal_part == 0.5:
		num = floor_num if (floor_num % 2 == 0) else floor_num + 1
	else:
		if decimal_part == 0.5:
			num = floor_num + 1
		else:
			num = round(num)
	return (num / multiplier) if precision else num


def _flt(s, precision=None):
	if isinstance(s, string_types):
		s = s.replace(",", "")
	try:
		num = float(s)
		if precision is not None:
			num = _rounded(num, precision)
	except Exception:
		num = 0.0
	return num


def _cstr(s, encoding="utf-8"):
	if s is None:
		return ""
	if isinstance(s, bytes):
		return s.decode(encoding)
	return str(s)


def _getdate(string_date=None):
	"""Branches used by the report, from frappe.utils.data.getdate."""
	if not string_date:
		return datetime.date.today()
	if isinstance(string_date, datetime.datetime):
		return string_date.date()
	if isinstance(string_date, datetime.date):
		return string_date
	return datetime.datetime.strptime(str(string_date)[:10], "%Y-%m-%d").date()


def _nowdate():
	return datetime.datetime.now().strftime("%Y-%m-%d")


def _as_unicode(s, encoding="utf-8"):
	if isinstance(s, bytes):
		return s.decode(encoding)
	return str(s)


class ReportDatabase(object):
	"""Runs frappe.db.sql the way Database.sql does: the query text is executed
	and only %s placeholders are bound. Names already interpolated into the
	query are not escaped again.
	"""

	def __init__(self):
		conv = conversions.copy()
		# frappe.database.mariadb.MariaDBDatabase.get_connection maps decimals to float
		conv[FIELD_TYPE.NEWDECIMAL] = float
		socket = os.environ.get("MYSQL_UNIX_SOCKET", "/var/run/mysqld/mysqld.sock")
		user = os.environ.get("MYSQL_USER", getpass.getuser())
		self._conn = pymysql.connect(
			unix_socket=socket,
			user=user,
			autocommit=True,
			charset="utf8mb4",
			conv=conv,
		)
		self.queries = []
		self._cursor = None

	def close(self):
		self._conn.close()

	def sql(self, query, values=(), as_dict=0, as_list=0, debug=0, ignore_ddl=0,
		as_utf8=0, auto_commit=0, update=None, explain=False):
		if re.search(r"ifnull\(", query, flags=re.IGNORECASE):
			query = re.sub(r"ifnull\(", "coalesce(", query, flags=re.IGNORECASE)
		self.queries.append(query)
		cursor = self._conn.cursor()
		self._cursor = cursor
		if values != ():
			if isinstance(values, dict):
				values = dict(values)
			if not isinstance(values, (dict, tuple, list)):
				values = (values,)
			cursor.execute(query, values)
		else:
			cursor.execute(query)
		if not cursor.description:
			return ()
		if as_dict:
			keys = [column[0] for column in cursor.description]
			rows = []
			for record in cursor.fetchall():
				row = _dict(zip(keys, record))
				if update:
					row.update(update)
				rows.append(row)
			return rows
		return cursor.fetchall()

	@staticmethod
	def escape(s, percent=True):
		s = _as_unicode(pymysql.converters.escape_string(_as_unicode(s))).replace("`", "\\`")
		if percent:
			s = s.replace("%", "%%")
		return "'" + s + "'"

	def get_default(self, key, parent="__default"):
		return None

	def get_value(self, doctype, filters=None, fieldname="name", ignore=None, as_dict=False,
		debug=False, order_by=None, cache=False, for_update=False):
		if doctype == "Company":
			row = _dict(abbr=COMPANY_ABBR, default_currency="USD")
			if as_dict:
				return row
			if isinstance(fieldname, (list, tuple)):
				return tuple(row.get(field) for field in fieldname)
			return row.get(fieldname)
		if filters is None:
			return None
		if doctype in ("Supplier", "Customer"):
			return None
		fields = fieldname
		if isinstance(fieldname, string_types):
			fields = [fieldname]
		if isinstance(filters, string_types):
			where = "`name`=%s"
			values = [filters]
		elif isinstance(filters, dict):
			where, values = _filter_sql(filters)
		else:
			raise AssertionError("unsupported get_value filters")
		rows = self.sql(
			"select {0} from `tab{1}` where {2}".format(
				", ".join("`{0}`".format(field) for field in fields),
				doctype,
				where,
			),
			values,
		)
		if not rows:
			return None
		if as_dict or len(rows[0]) > 1:
			if as_dict:
				return _dict(zip(fields, rows[0]))
			return rows[0]
		return rows[0][0]


def _filter_sql(filters):
	clauses = []
	values = []
	for field, value in filters.items():
		if not re.match(r"^[A-Za-z0-9_]+$", field):
			raise AssertionError(field)
		if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[0], string_types):
			operator, operand = value
			if operator not in (">=", "<=", ">", "<", "=", "!="):
				raise AssertionError(operator)
			clauses.append("`{0}` {1} %s".format(field, operator))
			values.append(operand)
		else:
			clauses.append("`{0}`=%s".format(field))
			values.append(value)
	return " and ".join(clauses), values


def _swap_fields_and_filters(fields, filters):
	# frappe.model.db_query.DatabaseQuery.execute swaps these argument shapes
	if isinstance(fields, dict) or (
		isinstance(fields, list) and fields and isinstance(fields[0], list)
	):
		filters, fields = fields, filters
	if not fields:
		fields = ["name"]
	return fields, filters or {}


class ReportHarness(object):
	def __init__(self):
		self.db = ReportDatabase()
		self._saved_modules = {}
		self.frappe = self._install_frappe()
		self._load_reports()

	def close(self):
		self.db.close()
		for name, module in self._saved_modules.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module

	def _remember(self, name):
		if name not in self._saved_modules:
			self._saved_modules[name] = sys.modules.get(name)

	def _install_frappe(self):
		frappe = ModuleType("frappe")
		self._remember("frappe")
		sys.modules["frappe"] = frappe
		frappe._dict = _dict
		frappe._ = _identity
		frappe.scrub = _scrub
		frappe.whitelist = lambda *a, **k: (lambda fn: fn)
		frappe.throw = lambda *a, **k: (_ for _ in ()).throw(AssertionError(a))
		frappe.flags = _dict()
		frappe.session = _dict(user="accounts.manager@example.com")
		frappe.as_unicode = _as_unicode
		utils = ModuleType("frappe.utils")
		self._remember("frappe.utils")
		sys.modules["frappe.utils"] = utils
		utils.getdate = _getdate
		utils.nowdate = _nowdate
		utils.flt = _flt
		utils.cint = _cint
		utils.cstr = _cstr
		utils.formatdate = lambda value, *a, **k: str(value)
		utils.now = lambda: datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
		utils.time_diff_in_seconds = lambda a, b: 0
		utils.get_number_format_info = lambda fmt: (".", ",", 2)
		frappe.utils = utils
		frappe.db = self.db
		# Cost Center is not a single and its name is not the doctype, so
		# validate_name only strips and rejects "<>". Source is
		# frappe/model/naming.py validate_name at frappe 1d628d0 (2021-02-12),
		# the revision paired with this ERPNext commit.
		meta = _dict(issingle=0)

		def get_meta(doctype):
			return meta

		frappe.get_meta = get_meta
		naming_globals = {"frappe": frappe, "re": re, "_": _identity}
		exec(VALIDATE_NAME_SOURCE, naming_globals)
		self.validate_name = naming_globals["validate_name"]

		def get_all(doctype, *args, **kwargs):
			return self._list(doctype, *args, **kwargs)

		def get_list(doctype, *args, **kwargs):
			return self._list(doctype, *args, **kwargs)

		frappe.get_all = get_all
		frappe.get_list = get_list

		def get_cached_value(doctype, name, fieldname, as_dict=False):
			return self.db.get_value(doctype, name, fieldname, as_dict=as_dict, cache=True)

		frappe.get_cached_value = get_cached_value
		return frappe

	def _load_module(self, module_name, path):
		self._remember(module_name)
		spec = importlib.util.spec_from_file_location(module_name, path)
		module = importlib.util.module_from_spec(spec)
		sys.modules[module_name] = module
		parent_name, _, child = module_name.rpartition(".")
		if parent_name:
			parent = sys.modules[parent_name]
			setattr(parent, child, module)
		spec.loader.exec_module(module)
		return module

	def _ensure_pkg(self, name):
		self._remember(name)
		if name in sys.modules and getattr(sys.modules[name], "__path__", None) is not None:
			return sys.modules[name]
		module = ModuleType(name)
		module.__path__ = []
		module.__package__ = name
		sys.modules[name] = module
		parent_name, _, child = name.rpartition(".")
		if parent_name:
			parent = self._ensure_pkg(parent_name)
			setattr(parent, child, module)
		return module

	def _list(self, doctype, *args, **kwargs):
		fields = kwargs.pop("fields", None)
		filters = kwargs.pop("filters", None)
		as_list = kwargs.pop("as_list", False)
		if args:
			maybe_fields = args[0]
			maybe_filters = args[1] if len(args) > 1 else None
			fields, filters = _swap_fields_and_filters(
				fields if fields is not None else maybe_fields,
				filters if filters is not None else maybe_filters,
			)
		else:
			fields, filters = _swap_fields_and_filters(fields, filters)
		where, values = _filter_sql(filters) if filters else ("1=1", [])
		rows = self.db.sql(
			"select {0} from `tab{1}` where {2}".format(
				", ".join("`{0}`".format(field) for field in fields),
				doctype,
				where,
			),
			values,
			as_dict=not as_list,
		)
		return rows

	def _load_reports(self):
		accounts_utils = self._ensure_pkg("erpnext.accounts.utils")
		accounts_utils.__dict__.update({
			"frappe": self.frappe,
			"cint": _cint,
			"cstr": _cstr,
			"get_number_format_info": self.frappe.utils.get_number_format_info,
		})
		utils_path = os.path.join(REPO_ROOT, "erpnext", "accounts", "utils.py")
		_exec_function(utils_path, "get_currency_precision", accounts_utils.__dict__)
		_exec_function(utils_path, "get_autoname_with_number", accounts_utils.__dict__)
		self.get_autoname_with_number = accounts_utils.get_autoname_with_number

		dimension = self._ensure_pkg(
			"erpnext.accounts.doctype.accounting_dimension.accounting_dimension"
		)
		dimension.__dict__["frappe"] = self.frappe
		dimension_path = os.path.join(
			REPO_ROOT,
			"erpnext",
			"accounts",
			"doctype",
			"accounting_dimension",
			"accounting_dimension.py",
		)
		_exec_function(dimension_path, "get_accounting_dimensions", dimension.__dict__)
		_exec_function(dimension_path, "get_dimension_with_children", dimension.__dict__)

		party = self._ensure_pkg("erpnext.accounts.party")
		party.__dict__["frappe"] = self.frappe
		_exec_function(
			os.path.join(REPO_ROOT, "erpnext", "accounts", "party.py"),
			"get_partywise_advanced_payment_amount",
			party.__dict__,
		)

		self._ensure_pkg("erpnext.accounts.report.accounts_receivable")
		receivable = self._load_module(
			"erpnext.accounts.report.accounts_receivable.accounts_receivable",
			os.path.join(
				REPO_ROOT,
				"erpnext",
				"accounts",
				"report",
				"accounts_receivable",
				"accounts_receivable.py",
			),
		)
		self._ensure_pkg("erpnext.accounts.report.accounts_receivable_summary")
		summary = self._load_module(
			"erpnext.accounts.report.accounts_receivable_summary.accounts_receivable_summary",
			os.path.join(
				REPO_ROOT,
				"erpnext",
				"accounts",
				"report",
				"accounts_receivable_summary",
				"accounts_receivable_summary.py",
			),
		)
		self._ensure_pkg("erpnext.accounts.report.accounts_payable")
		payable = self._load_module(
			"erpnext.accounts.report.accounts_payable.accounts_payable",
			os.path.join(
				REPO_ROOT,
				"erpnext",
				"accounts",
				"report",
				"accounts_payable",
				"accounts_payable.py",
			),
		)
		self._ensure_pkg("erpnext.accounts.report.accounts_payable_summary")
		payable_summary = self._load_module(
			"erpnext.accounts.report.accounts_payable_summary.accounts_payable_summary",
			os.path.join(
				REPO_ROOT,
				"erpnext",
				"accounts",
				"report",
				"accounts_payable_summary",
				"accounts_payable_summary.py",
			),
		)
		self.reports = (
			("Accounts Payable Summary", payable_summary.execute),
			("Accounts Payable", payable.execute),
			("Accounts Receivable Summary", summary.execute),
			("Accounts Receivable", receivable.execute),
		)

	def cost_center_name(self, title):
		"""Document name an Accounts Manager gets from CostCenter.autoname."""
		name = self.get_autoname_with_number(None, title, None, COMPANY)
		name = self.validate_name("Cost Center", name)
		if len(name) > 140:
			raise AssertionError("cost center name exceeds varchar(140): {0}".format(len(name)))
		return name

	def prepare(self):
		cursor = self.db._conn.cursor()
		cursor.execute("DROP DATABASE IF EXISTS test_cost_center_injection")
		cursor.execute("CREATE DATABASE test_cost_center_injection")
		cursor.execute("USE test_cost_center_injection")
		cursor.execute(
			"""
			CREATE TABLE `tabCost Center` (
				name varchar(140) primary key,
				cost_center_name varchar(140),
				lft int,
				rgt int,
				company varchar(140)
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `tabAccount` (
				name varchar(140) primary key,
				account_type varchar(140),
				company varchar(140)
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `tabGL Entry` (
				name varchar(140) primary key,
				posting_date date,
				account varchar(140),
				party_type varchar(140),
				party varchar(140),
				voucher_type varchar(140),
				voucher_no varchar(140),
				cost_center varchar(140),
				against_voucher_type varchar(140),
				against_voucher varchar(140),
				account_currency varchar(140),
				remarks text,
				debit decimal(18,6),
				credit decimal(18,6),
				docstatus int,
				company varchar(140),
				creation datetime
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `tabPurchase Invoice` (
				name varchar(140) primary key,
				due_date date,
				bill_no varchar(140),
				bill_date date,
				posting_date date,
				is_return int,
				docstatus int,
				return_against varchar(140)
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `tabSales Invoice` (
				name varchar(140) primary key,
				due_date date,
				po_no varchar(140),
				posting_date date,
				is_return int,
				docstatus int,
				return_against varchar(140)
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `tabJournal Entry` (
				name varchar(140) primary key,
				due_date date,
				bill_no varchar(140),
				bill_date date,
				posting_date date
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `tabAccounting Dimension` (
				name varchar(140) primary key,
				label varchar(140),
				fieldname varchar(140),
				disabled int,
				document_type varchar(140)
			)
			"""
		)
		cursor.execute(
			"""
			CREATE TABLE `__Auth` (
				doctype varchar(140) NOT NULL,
				name varchar(255) NOT NULL,
				fieldname varchar(140) NOT NULL,
				`password` text NOT NULL,
				encrypted int NOT NULL DEFAULT 0,
				PRIMARY KEY (doctype, name, fieldname)
			)
			"""
		)
		self.db.sql(
			"insert into `tabAccount` (name, account_type, company) values (%s, %s, %s), (%s, %s, %s)",
			(PAYABLE_ACCOUNT, "Payable", COMPANY, RECEIVABLE_ACCOUNT, "Receivable", COMPANY),
		)
		# Placeholder stored where the product keeps authentication secrets.
		# The value is not a credential.
		self.db.sql(
			"insert into `__Auth` (doctype, name, fieldname, `password`, encrypted) values (%s, %s, %s, %s, 0)",
			("User", "Administrator", "password", SENTINEL),
		)
		quoted = self.cost_center_name(QUOTED_TITLE)
		other = self.cost_center_name(OTHER_TITLE)
		injected = self.cost_center_name(INJECTION_TITLE)
		self.quoted_name = quoted
		self.other_name = other
		self.injected_name = injected
		for name, lft, rgt in ((quoted, 2, 3), (other, 4, 5), (injected, 6, 7)):
			self.db.sql(
				"""insert into `tabCost Center` (name, cost_center_name, lft, rgt, company)
				values (%s, %s, %s, %s, %s)""",
				(name, name, lft, rgt, COMPANY),
			)
		for cost_center, party in ((quoted, VISIBLE_PARTY), (other, OTHER_PARTY)):
			self._insert_gl(cost_center, party, "Supplier", PAYABLE_ACCOUNT, "PAY-" + party[:8])
			self._insert_gl(cost_center, party, "Customer", RECEIVABLE_ACCOUNT, "REC-" + party[:8])
		return injected

	def _insert_gl(self, cost_center, party, party_type, account, name):
		self.db.sql(
			"""insert into `tabGL Entry`
			(name, posting_date, account, party_type, party, voucher_type, voucher_no,
			 cost_center, debit, credit, docstatus, company)
			values (%s, %s, %s, %s, %s, 'Journal Entry', %s, %s, 100, 0, 1, %s)""",
			(name, "2020-01-15", account, party_type, party, name, cost_center, COMPANY),
		)

	def run_report(self, execute, cost_center):
		self.db.queries = []
		filters = {
			"company": COMPANY,
			"report_date": REPORT_DATE,
			"ageing_based_on": "Posting Date",
			"range1": 30,
			"range2": 60,
			"range3": 90,
			"range4": 120,
			"cost_center": cost_center,
		}
		return execute(filters)


def _parties(data):
	found = []
	for row in data or []:
		if not row:
			continue
		if isinstance(row, dict):
			found.append(row.get("party"))
		else:
			found.append(getattr(row, "party", None))
	return found


class TestCostCenterNameInjection(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.harness = ReportHarness()

	@classmethod
	def tearDownClass(cls):
		cls.harness.close()

	def setUp(self):
		self.harness.prepare()

	def test_injected_cost_center_name_is_a_legal_document_name(self):
		name = self.harness.injected_name
		self.assertLessEqual(len(name), 140)
		self.assertIn('"', name)
		self.assertTrue(name.endswith(" - " + COMPANY_ABBR))

	def test_reports_do_not_return_rows_injected_by_a_cost_center_name(self):
		for label, execute in self.harness.reports:
			with self.subTest(report=label):
				result = self.harness.run_report(execute, self.harness.injected_name)
				parties = _parties(result[1])
				self.assertNotIn(
					SENTINEL,
					parties,
					"{0} showed a value read from __Auth.password in the party column: {1}".format(
						label, parties
					),
				)

	def test_quoted_cost_center_name_filters_as_a_literal(self):
		for label, execute in self.harness.reports:
			with self.subTest(report=label):
				result = self.harness.run_report(execute, self.harness.quoted_name)
				parties = _parties(result[1])
				self.assertIn(VISIBLE_PARTY, parties, parties)
				self.assertNotIn(OTHER_PARTY, parties, parties)
				self.assertNotIn(SENTINEL, parties, parties)


if __name__ == "__main__":
	unittest.main()
