# -*- coding: utf-8 -*-
# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
from __future__ import unicode_literals

import unittest

import frappe
from frappe.utils import flt

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.payroll.doctype.employee_benefit_application.employee_benefit_application import (
	get_earning_components,
	get_earning_components_max_benefits,
	get_max_benefits,
	get_max_benefits_remaining,
)
from erpnext.payroll.doctype.employee_tax_exemption_declaration.test_employee_tax_exemption_declaration import (
	create_payroll_period,
)
from erpnext.payroll.doctype.salary_structure.test_salary_structure import (
	create_salary_structure_assignment,
)
from erpnext.payroll.doctype.salary_structure_assignment.salary_structure_assignment import (
	get_employee_currency,
)

# These tests fail while the lookups return another employee's pay to any
# signed-in user. They pass once each lookup allows the call only for an HR
# user or for the employee whose user id is the current user, and reads that
# same employee.

MAX_BENEFITS_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_max_benefits"
)
REMAINING_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_max_benefits_remaining"
)
COMPONENTS_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_earning_components"
)
COMPONENT_AMOUNT_METHOD = (
	"erpnext.payroll.doctype.employee_benefit_application."
	"employee_benefit_application.get_earning_components_max_benefits"
)
CURRENCY_METHOD = (
	"erpnext.payroll.doctype.salary_structure_assignment."
	"salary_structure_assignment.get_employee_currency"
)


class TestEmployeeBenefitLookupAuthorization(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")

		self.company = erpnext.get_default_company()
		self.on_date = "2020-06-15"
		self.period_name = "_Test Benefit Lookup Period"
		self.paid_amount = 15000
		self.cap_a = 50000
		self.cap_b = 100000
		self.amount_a = 5000
		self.amount_b = 40000
		self.component_a = "Benefit Lookup Flexi A"
		self.component_b = "Benefit Lookup Flexi B"
		self.user_a = "benefit-lookup-owner-a@example.com"
		self.user_b = "benefit-lookup-owner-b@example.com"
		self.hr_user = "benefit-lookup-hr@example.com"
		self.unlinked_user = "benefit-lookup-unlinked@example.com"

		original_holidays = frappe.db.get_single_value(
			"Payroll Settings", "include_holidays_in_total_working_days"
		)
		frappe.db.set_value("Payroll Settings", None, "include_holidays_in_total_working_days", 1)
		self.addCleanup(
			frappe.db.set_value,
			"Payroll Settings",
			None,
			"include_holidays_in_total_working_days",
			original_holidays,
		)

		self.payroll_period = create_payroll_period(
			name=self.period_name,
			company=self.company,
			start_date="2020-01-01",
			end_date="2020-12-31",
		)
		if str(self.payroll_period.start_date) != "2020-01-01" or str(self.payroll_period.end_date) != "2020-12-31":
			frappe.db.set_value("Payroll Period", self.payroll_period.name, "start_date", "2020-01-01")
			frappe.db.set_value("Payroll Period", self.payroll_period.name, "end_date", "2020-12-31")
			self.payroll_period.reload()
		self._ensure_user(self.hr_user, ["HR User", "HR Manager"])
		self._ensure_user(self.unlinked_user, ["Sales User"])
		self.employee_a = make_employee(self.user_a, company=self.company)
		self.employee_b = make_employee(self.user_b, company=self.company)

		self._ensure_component(self.component_a, self.cap_a)
		self._ensure_component(self.component_b, self.cap_b)
		structure_a = self._ensure_structure(
			"Benefit Lookup Structure A", self.component_a, self.amount_a, self.cap_a
		)
		structure_b = self._ensure_structure(
			"Benefit Lookup Structure B", self.component_b, self.amount_b, self.cap_b
		)
		assignment_a = create_salary_structure_assignment(
			self.employee_a,
			structure_a,
			from_date="2020-01-01",
			company=self.company,
			payroll_period=self.payroll_period,
		)
		assignment_b = create_salary_structure_assignment(
			self.employee_b,
			structure_b,
			from_date="2020-01-01",
			company=self.company,
			payroll_period=self.payroll_period,
		)
		# Distinct currencies so a lookup that ignores the employee id cannot
		# satisfy both callers with one row.
		frappe.db.set_value("Salary Structure Assignment", assignment_a.name, "currency", "INR")
		frappe.db.set_value("Salary Structure Assignment", assignment_b.name, "currency", "USD")
		self.currency_a = "INR"
		self.currency_b = "USD"
		self._replace_paid_benefit(self.employee_b, self.component_b, self.paid_amount)

	def test_other_employee_cannot_read_benefit_cap(self):
		frappe.set_user(self.user_a)
		self.assertRaises(
			frappe.PermissionError, get_max_benefits, self.employee_b, self.on_date
		)

	def test_unlinked_user_cannot_read_benefit_cap(self):
		frappe.set_user(self.unlinked_user)
		self.assertRaises(
			frappe.PermissionError, get_max_benefits, self.employee_b, self.on_date
		)

	def test_employee_reads_own_cap_only(self):
		frappe.set_user(self.user_a)
		self.assertEqual(flt(get_max_benefits(self.employee_a, self.on_date)), self.cap_a)
		frappe.set_user(self.user_b)
		self.assertEqual(flt(get_max_benefits(self.employee_b, self.on_date)), self.cap_b)

	def test_hr_user_can_read_benefit_cap(self):
		frappe.set_user(self.hr_user)
		self.assertEqual(flt(get_max_benefits(self.employee_b, self.on_date)), self.cap_b)
		self.assertEqual(flt(get_max_benefits(self.employee_a, self.on_date)), self.cap_a)

	def test_other_employee_cannot_read_remaining_benefit(self):
		frappe.set_user(self.user_a)
		self.assertRaises(
			frappe.PermissionError,
			get_max_benefits_remaining,
			self.employee_b,
			self.on_date,
			self.period_name,
		)
		frappe.set_user(self.unlinked_user)
		self.assertRaises(
			frappe.PermissionError,
			get_max_benefits_remaining,
			self.employee_b,
			self.on_date,
			self.period_name,
		)

	def test_employee_reads_own_remaining_benefit(self):
		frappe.set_user(self.user_b)
		remaining = get_max_benefits_remaining(self.employee_b, self.on_date, self.period_name)
		self.assertEqual(flt(remaining), self.cap_b - self.paid_amount)
		frappe.set_user(self.user_a)
		own_remaining = get_max_benefits_remaining(self.employee_a, self.on_date, self.period_name)
		self.assertEqual(flt(own_remaining), self.cap_a)

	def test_hr_user_can_read_remaining_benefit(self):
		frappe.set_user(self.hr_user)
		remaining = get_max_benefits_remaining(self.employee_b, self.on_date, self.period_name)
		self.assertEqual(flt(remaining), self.cap_b - self.paid_amount)

	def test_other_employee_cannot_list_flexible_components(self):
		frappe.set_user(self.user_a)
		self.assertRaises(frappe.PermissionError, self._list_components, self.employee_b)
		frappe.set_user(self.unlinked_user)
		self.assertRaises(frappe.PermissionError, self._list_components, self.employee_b)

	def test_employee_lists_only_own_flexible_components(self):
		frappe.set_user(self.user_a)
		self.assertEqual(self._list_components(self.employee_a), [self.component_a])
		frappe.set_user(self.user_b)
		self.assertEqual(self._list_components(self.employee_b), [self.component_b])

	def test_hr_user_can_list_flexible_components(self):
		frappe.set_user(self.hr_user)
		self.assertEqual(self._list_components(self.employee_b), [self.component_b])

	def test_other_employee_cannot_read_component_amount(self):
		# The amount query does not bind the component name, so today it
		# raises a database error. PermissionError has to be raised first.
		frappe.set_user(self.user_a)
		self.assertRaises(
			frappe.PermissionError,
			get_earning_components_max_benefits,
			self.employee_b,
			self.on_date,
			self.component_b,
		)
		frappe.set_user(self.unlinked_user)
		self.assertRaises(
			frappe.PermissionError,
			get_earning_components_max_benefits,
			self.employee_b,
			self.on_date,
			self.component_b,
		)

	def test_employee_is_not_refused_own_component_amount(self):
		frappe.set_user(self.user_b)
		try:
			get_earning_components_max_benefits(self.employee_b, self.on_date, self.component_b)
		except frappe.PermissionError:
			self.fail("employee was refused their own component amount lookup")

	def test_hr_user_is_not_refused_component_amount(self):
		frappe.set_user(self.hr_user)
		try:
			get_earning_components_max_benefits(self.employee_b, self.on_date, self.component_b)
		except frappe.PermissionError:
			self.fail("HR user was refused the component amount lookup")

	def test_other_employee_cannot_read_salary_currency(self):
		frappe.set_user(self.user_a)
		self.assertRaises(frappe.PermissionError, get_employee_currency, self.employee_b)
		frappe.set_user(self.unlinked_user)
		self.assertRaises(frappe.PermissionError, get_employee_currency, self.employee_b)

	def test_employee_reads_own_salary_currency(self):
		frappe.set_user(self.user_a)
		self.assertEqual(get_employee_currency(self.employee_a), self.currency_a)
		frappe.set_user(self.user_b)
		self.assertEqual(get_employee_currency(self.employee_b), self.currency_b)

	def test_hr_user_can_read_salary_currency(self):
		frappe.set_user(self.hr_user)
		self.assertEqual(get_employee_currency(self.employee_b), self.currency_b)

	def test_whitelisted_method_refuses_other_employee(self):
		"""The desk call /api/method/... is how a signed-in user reaches this."""
		for method, kwargs in (
			(MAX_BENEFITS_METHOD, {"employee": self.employee_b, "on_date": self.on_date}),
			(
				REMAINING_METHOD,
				{
					"employee": self.employee_b,
					"on_date": self.on_date,
					"payroll_period": self.period_name,
				},
			),
			(
				COMPONENTS_METHOD,
				{
					"doctype": "Salary Component",
					"txt": "",
					"searchfield": "name",
					"start": 0,
					"page_len": 20,
					"filters": {"employee": self.employee_b, "date": self.on_date},
				},
			),
			(
				COMPONENT_AMOUNT_METHOD,
				{
					"employee": self.employee_b,
					"date": self.on_date,
					"earning_component": self.component_b,
				},
			),
			(CURRENCY_METHOD, {"employee": self.employee_b}),
		):
			self.assertRaises(
				frappe.PermissionError, self._execute_whitelisted, self.user_a, method, kwargs
			)

		own_cap = self._execute_whitelisted(
			self.user_a,
			MAX_BENEFITS_METHOD,
			{"employee": self.employee_a, "on_date": self.on_date},
		)
		self.assertEqual(flt(own_cap), self.cap_a)

	def _list_components(self, employee):
		rows = get_earning_components(
			"Salary Component",
			"",
			"name",
			0,
			20,
			{"employee": employee, "date": self.on_date},
		)
		return [row[0] for row in rows]

	def _execute_whitelisted(self, user, method, kwargs):
		frappe.set_user(user)
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.form_dict = frappe._dict(kwargs)
		frappe.local.form_dict.cmd = method
		return frappe.handler.execute_cmd(method)

	def _ensure_user(self, email, roles):
		for role in roles:
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role}).insert(ignore_permissions=True)
		if frappe.db.exists("User", email):
			user = frappe.get_doc("User", email)
			current = set(d.role for d in user.roles)
			changed = False
			for role in roles:
				if role not in current:
					user.append("roles", {"role": role})
					changed = True
			if changed:
				user.save(ignore_permissions=True)
			return
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": email.split("@")[0],
			"send_welcome_email": 0,
			"user_type": "System User",
			"roles": [{"role": role} for role in roles],
		}).insert(ignore_permissions=True)

	def _ensure_component(self, name, max_benefit_amount):
		if frappe.db.exists("Salary Component", name):
			frappe.db.set_value("Salary Component", name, "depends_on_payment_days", 0)
			frappe.db.set_value("Salary Component", name, "pay_against_benefit_claim", 0)
			frappe.db.set_value("Salary Component", name, "max_benefit_amount", max_benefit_amount)
			return
		frappe.get_doc({
			"doctype": "Salary Component",
			"salary_component": name,
			"type": "Earning",
			"is_flexible_benefit": 1,
			"max_benefit_amount": max_benefit_amount,
			"depends_on_payment_days": 0,
			"pay_against_benefit_claim": 0,
		}).insert(ignore_permissions=True)

	def _ensure_structure(self, name, component, amount, max_benefits):
		if frappe.db.exists("Salary Structure", name):
			doc = frappe.get_doc("Salary Structure", name)
			if doc.docstatus == 1:
				frappe.db.set_value("Salary Structure", name, "max_benefits", max_benefits)
				frappe.db.sql(
					"""update `tabSalary Detail` set amount=%s
					where parent=%s and salary_component=%s and parentfield='earnings'""",
					(amount, name, component),
				)
				return doc.name
			frappe.delete_doc("Salary Structure", name, force=1)
		doc = frappe.get_doc({
			"doctype": "Salary Structure",
			"name": name,
			"company": self.company,
			"is_active": "Yes",
			"payroll_frequency": "Monthly",
			"currency": frappe.db.get_value("Company", self.company, "default_currency") or "INR",
			"max_benefits": max_benefits,
			"earnings": [{
				"salary_component": component,
				"amount": amount,
				"is_flexible_benefit": 1,
			}],
		})
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc.name

	def _replace_paid_benefit(self, employee, component, amount):
		slip_names = frappe.db.sql_list(
			"select name from `tabSalary Slip` where employee=%s", employee
		)
		for slip_name in slip_names:
			frappe.db.sql("delete from `tabSalary Detail` where parent=%s", slip_name)
			frappe.db.sql("delete from `tabSalary Slip` where name=%s", slip_name)

		slip = frappe.new_doc("Salary Slip")
		slip.name = "SAL-SLIP-BENEFIT-LOOKUP-{0}".format(employee)
		slip.employee = employee
		slip.employee_name = employee
		slip.company = self.company
		slip.posting_date = self.on_date
		slip.start_date = "2020-01-01"
		slip.end_date = "2020-01-31"
		slip.currency = self.currency_b if employee == self.employee_b else self.currency_a
		slip.exchange_rate = 1
		slip.payroll_frequency = "Monthly"
		slip.total_working_days = 31
		slip.payment_days = 31
		slip.docstatus = 1
		slip.db_insert()

		detail = frappe.new_doc("Salary Detail")
		detail.parent = slip.name
		detail.parenttype = "Salary Slip"
		detail.parentfield = "earnings"
		detail.salary_component = component
		detail.amount = amount
		detail.is_flexible_benefit = 1
		detail.idx = 1
		detail.db_insert()
