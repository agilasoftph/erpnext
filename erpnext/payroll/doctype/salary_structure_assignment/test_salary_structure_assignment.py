# -*- coding: utf-8 -*-
# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
from __future__ import unicode_literals

import unittest

import frappe
import erpnext
from frappe.utils import add_days, flt, nowdate

from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.leave_period.test_leave_period import create_leave_period
from erpnext.payroll.doctype.employee_benefit_application.employee_benefit_application import (
	get_earning_components,
	get_max_benefits,
	get_max_benefits_remaining,
)
from erpnext.payroll.doctype.employee_tax_exemption_declaration.test_employee_tax_exemption_declaration import (
	create_payroll_period,
)
from erpnext.payroll.doctype.salary_slip.test_salary_slip import setup_test
from erpnext.payroll.doctype.salary_structure.test_salary_structure import make_salary_structure
from erpnext.payroll.doctype.salary_structure_assignment.salary_structure_assignment import (
	get_employee_currency,
)

"""
Authorization tests for payroll reads keyed by an employee id.

These tests fail while a signed-in user who is neither in HR nor linked to the
employee can learn that employee's payroll currency, whether a salary structure
is assigned, or the benefit amounts stored on that assignment. They pass once
those reads refuse with frappe.PermissionError before any of that data is
returned.

frappe.only_for() does not satisfy these tests: the test runner sets
flags.in_test, and only_for returns immediately in that case. The check has to
run against the employee id on the request. A user linked to employee A must
still be refused for employee B. HR User may read any employee. The employee
linked to the caller may read their own currency.

Whitelisted reads covered here:
- get_employee_currency
- get_max_benefits
- get_max_benefits_remaining
- get_earning_components

Not covered:
- get_earning_components_max_benefits. The component name is passed as the
  as_dict argument of frappe.db.sql, so the query is not bound to that
  component and does not return the amount.

Document save covered here, because Employee is allowed to create it and
validate() reads Salary Structure Assignment for whatever employee id is on
the document:
- Leave Encashment

Not covered, because those callers are stopped by a permission check on a
different document before the assignment is read:
- Loan.validate -> validate_employee_currency_with_company_currency
  (Employee cannot create or write Loan)
- make_salary_slip (Salary Slip create and Salary Structure read are checked
  before the employee argument is used)
- get_employees (uses frappe.get_list, which checks permission)
"""

CURRENCY_METHOD = (
	"erpnext.payroll.doctype.salary_structure_assignment."
	"salary_structure_assignment.get_employee_currency"
)
MAX_BENEFITS_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_max_benefits"
)
REMAINING_BENEFITS_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_max_benefits_remaining"
)
EARNING_COMPONENTS_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_earning_components"
)
CALLER_USER = "ssa-auth-caller@example.com"
TARGET_USER = "ssa-auth-target@example.com"
UNASSIGNED_USER = "ssa-auth-unassigned@example.com"
HR_USER = "ssa-auth-hr@example.com"
PLAIN_USER = "ssa-auth-plain@example.com"

STRUCTURE_NAME = "SSA Auth Probe Structure"
COMPONENT_NAME = "SSA Auth Flexible Benefit"
LEAVE_TYPE_NAME = "SSA Auth Leave"
PROBE_BENEFITS = 123456
PROBE_COMPONENT_AMOUNT = 15000
CALLER_CURRENCY = "USD"
TARGET_CURRENCY = "EUR"


class TestSalaryStructureAssignment(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		setup_test()
		self.caller = make_employee(CALLER_USER)
		self.target = make_employee(TARGET_USER)
		self.unassigned = make_employee(UNASSIGNED_USER)
		self.hr_employee = make_employee(HR_USER)
		hr_user = frappe.get_doc("User", HR_USER)
		hr_user.add_roles("HR User")
		self._ensure_plain_user()
		self.structure = self._ensure_structure()
		self._assign(self.caller, CALLER_CURRENCY)
		self._assign(self.target, TARGET_CURRENCY)
		frappe.db.sql(
			"delete from `tabSalary Structure Assignment` where employee=%s",
			self.unassigned,
		)
		self.payroll_period = self._ensure_payroll_period()
		self.leave_period = self._ensure_leave_period()
		self._ensure_leave_type()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_guest_cannot_call_salary_currency_lookup(self):
		frappe.set_user("Guest")
		self._assert_permission_denied(
			CURRENCY_METHOD,
			(CALLER_CURRENCY, TARGET_CURRENCY),
			employee=self.target,
		)

	def test_signed_in_user_cannot_read_another_employees_currency(self):
		# Caller is a normal Employee, linked to a different employee than the one requested.
		self.assertIn(get_employee_currency, frappe.whitelisted)
		self.assertNotIn(get_employee_currency, frappe.guest_methods)
		frappe.set_user(CALLER_USER)
		self._assert_permission_denied(
			CURRENCY_METHOD,
			(TARGET_CURRENCY, CALLER_CURRENCY, "Salary Stucture", "Salary Structure"),
			employee=self.target,
		)

	def test_signed_in_user_cannot_tell_whether_a_salary_structure_is_assigned(self):
		# Assigned and unassigned employees must both be refused the same way.
		frappe.set_user(PLAIN_USER)
		self._assert_permission_denied(
			CURRENCY_METHOD,
			(TARGET_CURRENCY, "Salary Stucture", "Salary Structure"),
			employee=self.target,
		)
		self._assert_permission_denied(
			CURRENCY_METHOD,
			("Salary Stucture", "Salary Structure"),
			employee=self.unassigned,
		)

	def test_linked_employee_can_read_own_currency(self):
		frappe.set_user(CALLER_USER)
		self.assertEqual(self._call(CURRENCY_METHOD, employee=self.caller), CALLER_CURRENCY)

	def test_hr_user_can_read_any_employee_currency(self):
		frappe.set_user(HR_USER)
		self.assertEqual(self._call(CURRENCY_METHOD, employee=self.target), TARGET_CURRENCY)
		with self.assertRaises(frappe.ValidationError) as caught:
			self._call(CURRENCY_METHOD, employee=self.unassigned)
		self.assertFalse(isinstance(caught.exception, frappe.PermissionError))

	def test_denied_currency_lookup_does_not_change_assignments(self):
		frappe.set_user(PLAIN_USER)
		before = frappe.db.count("Salary Structure Assignment")
		self._assert_permission_denied(
			CURRENCY_METHOD,
			(TARGET_CURRENCY,),
			employee=self.target,
		)
		self.assertEqual(frappe.db.count("Salary Structure Assignment"), before)

	def test_signed_in_user_cannot_read_max_benefits_for_another_employee(self):
		self.assertIn(get_max_benefits, frappe.whitelisted)
		frappe.set_user(PLAIN_USER)
		self._assert_permission_denied(
			MAX_BENEFITS_METHOD,
			(str(PROBE_BENEFITS),),
			employee=self.target,
			on_date=nowdate(),
		)
		self._assert_permission_denied(
			MAX_BENEFITS_METHOD,
			(str(PROBE_BENEFITS),),
			employee=self.unassigned,
			on_date=nowdate(),
		)
		frappe.set_user(HR_USER)
		self.assertEqual(
			flt(self._call(MAX_BENEFITS_METHOD, employee=self.target, on_date=nowdate())),
			PROBE_BENEFITS,
		)

	def test_signed_in_user_cannot_read_remaining_benefits_for_another_employee(self):
		self.assertIn(get_max_benefits_remaining, frappe.whitelisted)
		frappe.set_user(PLAIN_USER)
		self._assert_permission_denied(
			REMAINING_BENEFITS_METHOD,
			(str(PROBE_BENEFITS),),
			employee=self.target,
			on_date=nowdate(),
			payroll_period=self.payroll_period.name,
		)
		self._assert_permission_denied(
			REMAINING_BENEFITS_METHOD,
			(str(PROBE_BENEFITS),),
			employee=self.unassigned,
			on_date=nowdate(),
			payroll_period=self.payroll_period.name,
		)

	def test_signed_in_user_cannot_list_another_employees_earning_components(self):
		frappe.set_user(PLAIN_USER)
		self._assert_permission_denied(
			EARNING_COMPONENTS_METHOD,
			(COMPONENT_NAME, "Salary Structure not found"),
			**self._component_query(self.target)
		)
		self._assert_permission_denied(
			EARNING_COMPONENTS_METHOD,
			(COMPONENT_NAME, "Salary Structure not found"),
			**self._component_query(self.unassigned)
		)
		self.assertIn(get_earning_components, frappe.whitelisted)
		frappe.set_user(HR_USER)
		rows = self._call(EARNING_COMPONENTS_METHOD, **self._component_query(self.target))
		self.assertIn(COMPONENT_NAME, [row[0] for row in rows])

	def test_leave_encashment_for_another_employee_is_refused_before_save(self):
		# Employee may create Leave Encashment. validate() reads the assignment
		# for the employee on the document, which must be the employee that was
		# authorized, not a different id supplied on the form.
		for employee in (self.target, self.unassigned):
			frappe.set_user(PLAIN_USER)
			before = frappe.db.count("Leave Encashment")
			doc = frappe.get_doc({
				"doctype": "Leave Encashment",
				"employee": employee,
				"leave_type": LEAVE_TYPE_NAME,
				"leave_period": self.leave_period.name,
				"company": erpnext.get_default_company(),
				"currency": erpnext.get_default_currency(),
			})
			with self.assertRaises(frappe.PermissionError) as caught:
				doc.insert()
			message = str(caught.exception)
			self.assertNotIn(TARGET_CURRENCY, message)
			self.assertNotIn(CALLER_CURRENCY, message)
			self.assertNotIn("Salary Stucture", message)
			self.assertNotIn("Salary Structure", message)
			self.assertEqual(frappe.db.count("Leave Encashment"), before)

	def _assert_permission_denied(self, method, forbidden_text, **kwargs):
		before_assignments = frappe.db.count("Salary Structure Assignment")
		try:
			result = self._call(method, **kwargs)
		except frappe.PermissionError as exc:
			message = str(exc)
			for text in forbidden_text:
				self.assertNotIn(text, message)
		else:
			self.fail("{0} returned {1!r} to {2}".format(method, result, frappe.session.user))
		self.assertEqual(frappe.db.count("Salary Structure Assignment"), before_assignments)

	def _call(self, method, **kwargs):
		from frappe.handler import execute_cmd

		frappe.local.form_dict = frappe._dict(kwargs)
		frappe.local.form_dict.cmd = method
		# GET is allowed on whitelisted methods and is not subject to the CSRF check.
		previous_request = getattr(frappe.local, "request", None)
		frappe.local.request = frappe._dict(method="GET")
		try:
			return execute_cmd(method)
		finally:
			if previous_request is None:
				try:
					del frappe.local.request
				except Exception:
					pass
			else:
				frappe.local.request = previous_request

	def _component_query(self, employee):
		return {
			"doctype": "Salary Component",
			"txt": "",
			"searchfield": "name",
			"start": 0,
			"page_len": 20,
			"filters": {"employee": employee, "date": nowdate()},
		}

	def _ensure_plain_user(self):
		if frappe.db.exists("User", PLAIN_USER):
			user = frappe.get_doc("User", PLAIN_USER)
		else:
			user = frappe.get_doc({
				"doctype": "User",
				"email": PLAIN_USER,
				"first_name": "SSA Auth Plain",
				"send_welcome_email": 0,
				"user_type": "System User",
				"roles": [{"doctype": "Has Role", "role": "Employee"}],
			})
			user.insert(ignore_permissions=True)
		user.add_roles("Employee")
		# This account is signed in and is not linked to any employee.
		frappe.db.sql("delete from `tabEmployee` where user_id=%s", PLAIN_USER)
		frappe.db.sql(
			"delete from `tabUser Permission` where user=%s",
			PLAIN_USER,
		)

	def _ensure_payroll_period(self):
		company = erpnext.get_default_company()
		existing = frappe.db.sql(
			"""select name from `tabPayroll Period`
			where company=%s and %s between start_date and end_date limit 1""",
			(company, nowdate()),
		)
		if existing:
			return frappe.get_doc("Payroll Period", existing[0][0])
		return create_payroll_period(name="_Test SSA Auth Payroll Period", company=company)

	def _ensure_leave_period(self):
		company = erpnext.get_default_company()
		existing = frappe.db.get_value("Leave Period", {"company": company}, "name")
		if existing:
			return frappe.get_doc("Leave Period", existing)
		return create_leave_period("1990-01-01", "1990-12-31", company=company)

	def _ensure_leave_type(self):
		if frappe.db.exists("Leave Type", LEAVE_TYPE_NAME):
			return
		frappe.get_doc({
			"doctype": "Leave Type",
			"leave_type_name": LEAVE_TYPE_NAME,
			"allow_encashment": 0,
		}).insert(ignore_permissions=True)

	def _ensure_structure(self):
		component_amount = PROBE_BENEFITS + PROBE_COMPONENT_AMOUNT
		if not frappe.db.exists("Salary Component", COMPONENT_NAME):
			frappe.get_doc({
				"doctype": "Salary Component",
				"salary_component": COMPONENT_NAME,
				"type": "Earning",
				"is_flexible_benefit": 1,
				"max_benefit_amount": component_amount,
				"is_tax_applicable": 0,
			}).insert(ignore_permissions=True)
		else:
			frappe.db.set_value("Salary Component", COMPONENT_NAME, {
				"is_flexible_benefit": 1,
				"max_benefit_amount": component_amount,
			})

		frappe.db.sql("delete from `tabSalary Detail` where parent=%s", STRUCTURE_NAME)
		frappe.db.sql("delete from `tabSalary Structure` where name=%s", STRUCTURE_NAME)
		doc = make_salary_structure(STRUCTURE_NAME, "Monthly", dont_submit=True)
		doc.append("earnings", {
			"salary_component": COMPONENT_NAME,
			"amount": PROBE_COMPONENT_AMOUNT,
			"is_flexible_benefit": 1,
		})
		doc.max_benefits = PROBE_BENEFITS
		doc.save()
		doc.submit()
		return doc.name

	def _assign(self, employee, currency):
		frappe.db.sql(
			"delete from `tabSalary Structure Assignment` where employee=%s",
			employee,
		)
		doc = frappe.new_doc("Salary Structure Assignment")
		doc.employee = employee
		doc.salary_structure = self.structure
		doc.from_date = add_days(nowdate(), -1)
		doc.company = erpnext.get_default_company()
		doc.base = 10000
		doc.currency = currency
		doc.save(ignore_permissions=True)
		doc.submit()
		# The lookup reads this column. Keep the two employees distinct even
		# though they share one salary structure.
		frappe.db.set_value(
			"Salary Structure Assignment", doc.name, "currency", currency, update_modified=False
		)
		return doc.name
