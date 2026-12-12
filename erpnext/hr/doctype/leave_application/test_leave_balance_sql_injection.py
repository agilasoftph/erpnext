# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Regression tests for leave-type SQL interpolation.

These tests fail while leave type (and the same pattern on leave encashment)
is concatenated into SQL. They pass once those values are bound parameters
and the whitelisted balance lookup rejects a caller who cannot read that
employee's leave records.

Run on a site:
  bench --site test_site run-tests --module erpnext.hr.doctype.leave_application.test_leave_balance_sql_injection

Without a site, the same module drives the real functions through PyMySQL:
  python3 erpnext/hr/doctype/leave_application/test_leave_balance_sql_injection.py
"""
from __future__ import unicode_literals

import inspect
import os
import unittest


MARKER = "payroll-row-marker"
EMPLOYEE = "_T-Employee-00001"
ON_DATE = "2019-06-01"
LEDGER_NAME = "SQLi Leave Ledger"
ALLOCATION_NAME = "SQLi Leave Allocation"
OUTSIDER = "leave-balance-outsider@example.com"

_TARGETS = None


def _load_targets():
	global _TARGETS
	if _TARGETS:
		return _TARGETS

	try:
		import frappe
	except ImportError:
		frappe = _install_driver()

	from erpnext.hr.doctype.leave_application.leave_application import (
		get_leave_allocation_records,
		get_leave_balance_on,
	)
	from erpnext.hr.doctype.leave_encashment.leave_encashment import LeaveEncashment

	_TARGETS = (frappe, get_leave_allocation_records, get_leave_balance_on, LeaveEncashment)
	return _TARGETS


def _install_driver():
	"""Stand-in for frappe.db.sql that follows MariaDBDatabase.sql.

	Query text and values are handed to PyMySQL 0.9.3 Cursor.execute, which
	escapes only the placeholders (pymysql/cursors.py mogrify). The leave
	application code builds the statement before that call.
	"""
	import getpass
	import sys
	import types
	from datetime import date, datetime

	import pymysql

	connection = pymysql.connect(
		unix_socket="/var/run/mysqld/mysqld.sock",
		user=getpass.getuser(),
		database="leave_sqli_test",
		charset="utf8mb4",
	)

	class _dict(dict):
		def __getattr__(self, key):
			ret = self.get(key)
			if not ret and key.startswith("__"):
				raise AttributeError()
			return ret

		def __setattr__(self, key, value):
			self[key] = value

	class PermissionError(Exception):
		pass

	class Session(object):
		def __init__(self):
			self.user = "Administrator"
			self.sid = "Administrator"

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		def inner(fn):
			frappe.whitelisted.append(fn)
			if allow_guest:
				frappe.guest_methods.append(fn)
			return fn
		return inner

	def sql(query, values=(), as_dict=0, *args, **kwargs):
		# Same branch as frappe.database.database.Database.sql: when values
		# are present, the cursor binds them; otherwise the query is sent as-is.
		cursor = connection.cursor()
		try:
			if values != ():
				if isinstance(values, dict):
					values = dict(values)
				if not isinstance(values, (dict, tuple, list)):
					values = (values,)
				cursor.execute(query, values)
			else:
				cursor.execute(query)
			if not cursor.description:
				connection.commit()
				return ()
			rows = cursor.fetchall()
			if as_dict:
				keys = [column[0] for column in cursor.description]
				return [_dict(zip(keys, row)) for row in rows]
			return rows
		finally:
			cursor.close()

	def call(fn, *args, **kwargs):
		if isinstance(fn, str):
			raise AssertionError(fn)
		spec = inspect.getfullargspec(fn)
		fnargs, varkw = spec.args, spec.varkw
		newargs = {}
		for key in kwargs:
			if (key in fnargs) or varkw:
				newargs[key] = kwargs.get(key)
		newargs.pop("ignore_permissions", None)
		newargs.pop("flags", None)
		return fn(*args, **newargs)

	def set_user(username):
		frappe.session.user = username
		frappe.session.sid = username

	def _parse_date(value):
		if isinstance(value, datetime):
			return value.date()
		if isinstance(value, date):
			return value
		return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()

	def date_diff(later, earlier):
		return (_parse_date(later) - _parse_date(earlier)).days

	def getdate(value):
		return _parse_date(value)

	def flt(value, precision=None):
		if value in (None, ""):
			return 0.0
		return float(value)

	def cint(value):
		try:
			return int(value)
		except Exception:
			return 0

	def nowdate():
		return ON_DATE

	def throw(msg, exc=Exception):
		raise exc(msg)

	frappe = types.ModuleType("frappe")
	frappe._dict = _dict
	frappe.whitelist = whitelist
	frappe.whitelisted = []
	frappe.guest_methods = []
	frappe.PermissionError = PermissionError
	frappe.ValidationError = type("ValidationError", (Exception,), {})
	frappe.session = Session()
	frappe.db = types.SimpleNamespace(sql=sql)
	frappe.get_all = lambda *args, **kwargs: []
	frappe.call = call
	frappe.set_user = set_user
	frappe.throw = throw
	frappe._ = lambda msg, *args, **kwargs: msg
	sys.modules["frappe"] = frappe

	utils = types.ModuleType("frappe.utils")
	utils.cint = cint
	utils.cstr = str
	utils.date_diff = date_diff
	utils.flt = flt
	utils.formatdate = str
	utils.getdate = getdate
	utils.get_link_to_form = lambda *args, **kwargs: ""
	utils.comma_or = lambda values: ""
	utils.get_fullname = lambda value: value
	utils.add_days = lambda value, days: value
	utils.nowdate = nowdate
	utils.get_datetime_str = str
	sys.modules["frappe.utils"] = utils

	document = types.ModuleType("frappe.model.document")
	document.Document = type("Document", (object,), {})
	model = types.ModuleType("frappe.model")
	model.__path__ = []
	model.document = document
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document

	def _stub(name):
		module = sys.modules.get(name)
		if module is None:
			module = types.ModuleType(name)
			module.__path__ = []
			module.__package__ = name
			sys.modules[name] = module
			if "." in name:
				parent_name, attr = name.rsplit(".", 1)
				parent = _stub(parent_name)
				setattr(parent, attr, module)
		return module

	_stub("erpnext")
	_stub("erpnext.hr")
	_stub("erpnext.hr.utils").set_employee_name = lambda doc: None
	_stub("erpnext.hr.utils").get_leave_period = lambda *args, **kwargs: None
	_stub("erpnext.hr.doctype")
	_stub("erpnext.hr.doctype.leave_block_list")
	_stub("erpnext.hr.doctype.leave_block_list.leave_block_list").get_applicable_block_dates = (
		lambda *args, **kwargs: []
	)
	_stub("erpnext.hr.doctype.employee")
	_stub("erpnext.hr.doctype.employee.employee").get_holiday_list_for_employee = (
		lambda *args, **kwargs: None
	)
	_stub("erpnext.buying")
	_stub("erpnext.buying.doctype")
	_stub("erpnext.buying.doctype.supplier_scorecard")
	_stub("erpnext.buying.doctype.supplier_scorecard.supplier_scorecard").daterange = (
		lambda *args, **kwargs: []
	)
	_stub("erpnext.hr.doctype.leave_ledger_entry")
	_stub("erpnext.hr.doctype.leave_ledger_entry.leave_ledger_entry").create_leave_ledger_entry = (
		lambda *args, **kwargs: None
	)
	_stub("erpnext.payroll")
	_stub("erpnext.payroll.doctype")
	_stub("erpnext.payroll.doctype.salary_structure_assignment")
	_stub(
		"erpnext.payroll.doctype.salary_structure_assignment.salary_structure_assignment"
	).get_assigned_salary_structure = lambda *args, **kwargs: None
	_stub("erpnext.hr.doctype.leave_allocation")
	_stub("erpnext.hr.doctype.leave_allocation.leave_allocation").get_unused_leaves = (
		lambda *args, **kwargs: 0
	)

	repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
	if repo_root not in sys.path:
		sys.path.insert(0, repo_root)

	import importlib.util

	def _load(module_name, relative):
		path = os.path.join(os.path.dirname(__file__), relative)
		spec = importlib.util.spec_from_file_location(module_name, path)
		module = importlib.util.module_from_spec(spec)
		sys.modules[module_name] = module
		spec.loader.exec_module(module)
		return module

	_load(
		"erpnext.hr.doctype.leave_application.leave_application",
		"leave_application.py",
	)
	_load(
		"erpnext.hr.doctype.leave_encashment.leave_encashment",
		os.path.join("..", "leave_encashment", "leave_encashment.py"),
	)
	return frappe


class TestLeaveBalanceSQLInjection(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe, get_leave_allocation_records, get_leave_balance_on, LeaveEncashment = _load_targets()
		# Keep the functions on an instance so TestCase does not bind them.
		cls.api = type("API", (), {})()
		cls.api.frappe = frappe
		cls.api.get_leave_allocation_records = get_leave_allocation_records
		cls.api.get_leave_balance_on = get_leave_balance_on
		cls.api.LeaveEncashment = LeaveEncashment
		cls._prepare_rows()

	@classmethod
	def tearDownClass(cls):
		cls.api.frappe.db.sql("DELETE FROM `tabSQLiCanary`")
		cls.api.frappe.db.sql(
			"DELETE FROM `tabLeave Ledger Entry` WHERE name=%s", (LEDGER_NAME,)
		)
		cls.api.frappe.db.sql(
			"DELETE FROM `tabLeave Allocation` WHERE name=%s", (ALLOCATION_NAME,)
		)

	@classmethod
	def _prepare_rows(cls):
		cls.api.frappe.db.sql(
			"CREATE TABLE IF NOT EXISTS `tabSQLiCanary` (secret varchar(140))"
		)
		cls.api.frappe.db.sql("DELETE FROM `tabSQLiCanary`")
		cls.api.frappe.db.sql(
			"INSERT INTO `tabSQLiCanary` (secret) VALUES (%s)", (MARKER,)
		)
		cls._ensure_ledger()
		cls._ensure_allocation()

	@classmethod
	def _ensure_ledger(cls):
		columns = cls._column_names("tabLeave Ledger Entry")
		if "name" not in columns:
			if columns:
				cls.api.frappe.db.sql("DROP TABLE `tabLeave Ledger Entry`")
			cls.api.frappe.db.sql(
				"""CREATE TABLE `tabLeave Ledger Entry` (
					name varchar(140),
					employee varchar(140),
					leave_type varchar(140),
					from_date date,
					to_date date,
					docstatus int,
					transaction_type varchar(140),
					transaction_name varchar(140),
					holiday_list varchar(140),
					is_expired int,
					is_lwp int,
					is_carry_forward int,
					leaves decimal(18,6),
					company varchar(140)
				)"""
			)
		cls.api.frappe.db.sql(
			"DELETE FROM `tabLeave Ledger Entry` WHERE name=%s", (LEDGER_NAME,)
		)
		cls.api.frappe.db.sql(
			"""INSERT INTO `tabLeave Ledger Entry`
			(name, employee, leave_type, from_date, to_date, docstatus,
			 transaction_type, is_expired, is_lwp, is_carry_forward, leaves, company)
			VALUES (%s, %s, 'Annual', '2019-01-01', '2019-12-31', 1,
			 'Leave Allocation', 0, 0, 0, 5, '_Test Company')""",
			(LEDGER_NAME, EMPLOYEE),
		)

	@classmethod
	def _column_names(cls, table):
		if not cls.api.frappe.db.sql("SHOW TABLES LIKE %s", (table,)):
			return []
		return [row[0] for row in cls.api.frappe.db.sql("SHOW COLUMNS FROM `{0}`".format(table))]

	@classmethod
	def _ensure_allocation(cls):
		columns = cls._column_names("tabLeave Allocation")
		if "name" not in columns:
			if columns:
				cls.api.frappe.db.sql("DROP TABLE `tabLeave Allocation`")
			cls.api.frappe.db.sql(
				"""CREATE TABLE `tabLeave Allocation` (
					name varchar(140),
					employee varchar(140),
					leave_type varchar(140),
					from_date date,
					to_date date,
					docstatus int,
					total_leaves_allocated decimal(18,6),
					carry_forwarded_leaves_count decimal(18,6),
					company varchar(140)
				)"""
			)
		cls.api.frappe.db.sql(
			"DELETE FROM `tabLeave Allocation` WHERE name=%s", (ALLOCATION_NAME,)
		)
		cls.api.frappe.db.sql(
			"""INSERT INTO `tabLeave Allocation`
			(name, employee, leave_type, from_date, to_date, docstatus,
			 total_leaves_allocated, carry_forwarded_leaves_count, company)
			VALUES (%s, %s, 'Annual', '2019-01-01', '2019-12-31', 1, 5, 0, '_Test Company')""",
			(ALLOCATION_NAME, EMPLOYEE),
		)

	def tearDown(self):
		self.api.frappe.set_user("Administrator")

	def test_literal_leave_type_returns_matching_allocation(self):
		records = self.api.get_leave_allocation_records(EMPLOYEE, ON_DATE, "Annual")
		self.assertIn("Annual", records)
		self.assertEqual(records["Annual"]["total_leaves_allocated"], 5)

	def test_leave_type_subquery_cannot_change_allocation_rows(self):
		true_leave_type = (
			"nomatch' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='{0}".format(MARKER)
		)
		false_leave_type = (
			"nomatch' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='absent-marker"
		)
		matched = self.api.get_leave_allocation_records(EMPLOYEE, ON_DATE, true_leave_type)
		unmatched = self.api.get_leave_allocation_records(EMPLOYEE, ON_DATE, false_leave_type)
		self.assertEqual(dict(matched), dict(unmatched))
		self.assertFalse(matched)

	def test_get_leave_balance_on_does_not_run_leave_type_as_sql(self):
		leave_type = (
			"x' AND EXTRACTVALUE(1, CONCAT(0x7e, (SELECT secret FROM `tabSQLiCanary` LIMIT 1))) "
			"AND '1'='1"
		)
		try:
			result = self.api.frappe.call(
				self.api.get_leave_balance_on,
				cmd="erpnext.hr.doctype.leave_application.leave_application.get_leave_balance_on",
				employee=EMPLOYEE,
				leave_type=leave_type,
				date=ON_DATE,
				to_date=ON_DATE,
			)
		except Exception as exc:
			self.fail(
				"get_leave_balance_on executed leave_type as SQL: {0}".format(exc)
			)
		self.assertNotIn(MARKER, str(result))

	def test_outsider_cannot_query_employee_leave_balance(self):
		self.assertIn(self.api.get_leave_balance_on, self.api.frappe.whitelisted)
		self.api.frappe.set_user(OUTSIDER)
		with self.assertRaises(self.api.frappe.PermissionError):
			self.api.get_leave_balance_on(EMPLOYEE, "Annual", ON_DATE, ON_DATE)

	def test_leave_encashment_leave_type_cannot_read_other_tables(self):
		true_leave_type = (
			"nomatch' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='{0}".format(MARKER)
		)
		false_leave_type = (
			"nomatch' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='absent-marker"
		)
		self.assertIsNone(self._allocation_for(leave_type=true_leave_type))
		self.assertIsNone(self._allocation_for(leave_type=false_leave_type))

	def test_leave_encashment_date_cannot_read_other_tables(self):
		true_date = (
			"x' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='{0}' OR 'x".format(MARKER)
		)
		false_date = (
			"x' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='absent-marker' OR 'x"
		)
		self.assertIsNone(self._allocation_for(encashment_date=true_date, leave_type="Annual"))
		self.assertIsNone(self._allocation_for(encashment_date=false_date, leave_type="Annual"))

	def test_leave_encashment_employee_cannot_read_other_tables(self):
		true_employee = (
			"nobody' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='{0}".format(MARKER)
		)
		false_employee = (
			"nobody' OR (SELECT secret FROM `tabSQLiCanary` LIMIT 1)='absent-marker"
		)
		self.assertIsNone(self._allocation_for(employee=true_employee, leave_type="Annual"))
		self.assertIsNone(self._allocation_for(employee=false_employee, leave_type="Annual"))

	def _allocation_for(self, leave_type="Annual", employee=EMPLOYEE, encashment_date=ON_DATE):
		document = object.__new__(self.api.LeaveEncashment)
		document.leave_type = leave_type
		document.employee = employee
		document.encashment_date = encashment_date
		return document.get_leave_allocation()


if __name__ == "__main__":
	unittest.main()
