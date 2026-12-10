# -*- coding: utf-8 -*-
# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
from __future__ import unicode_literals
import unittest
import frappe, erpnext
from frappe.utils import nowdate, add_days
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.payroll.doctype.salary_component.test_salary_component import create_salary_component
from erpnext.payroll.doctype.salary_slip.test_salary_slip import make_employee_salary_slip, setup_test
from erpnext.payroll.doctype.salary_structure.test_salary_structure import make_salary_structure


class TestAdditionalSalary(unittest.TestCase):

	def setUp(self):
		setup_test()

	def tearDown(self):
		frappe.set_user("Administrator")
		for dt in ["Salary Slip", "Additional Salary", "Salary Structure Assignment", "Salary Structure"]:
			frappe.db.sql("delete from `tab%s`" % dt)

	def test_guest_cannot_call_additional_salary_lookup(self):
		"""Guests are already blocked by the whitelist. Keep that refusal."""
		victim, _attacker, _hr = self._make_additional_salary_parties()
		earning = get_additional_salary(victim, amount=4242)
		frappe.set_user("Guest")
		self._assert_lookup_refused(victim, "earnings", earning.amount, http_method="GET")

	def test_employee_cannot_read_another_employees_additional_salary(self):
		"""A signed-in employee must not learn another employee's additional salary."""
		victim, attacker, _hr = self._make_additional_salary_parties()
		earning = get_additional_salary(victim, amount=4242)
		deduction = get_additional_salary(
			victim,
			amount=3131,
			component="One Off Deduction",
			component_type="Deduction",
			is_recurring=0,
		)
		attacker_user = frappe.db.get_value("Employee", attacker, "user_id")
		frappe.set_user(attacker_user)
		self.assertFalse(frappe.has_permission("Additional Salary", "read"))
		# Authorize nothing for the victim. A check against the caller's own
		# employee, or against the Additional Salary doctype, must not be
		# followed by a query for the employee argument.
		self._assert_lookup_refused(victim, "earnings", earning.amount, http_method="GET")
		self._assert_lookup_refused(victim, "deductions", deduction.amount, http_method="POST")

	def test_unlinked_employee_role_cannot_read_additional_salary(self):
		"""A desk user who is not HR and has no employee record is refused."""
		victim, _attacker, _hr = self._make_additional_salary_parties()
		earning = get_additional_salary(victim, amount=5151)
		user = self._ensure_user("test_ads_unlinked@salary.com", ["Employee"])
		frappe.set_user(user)
		self.assertFalse(frappe.has_permission("Additional Salary", "read"))
		self._assert_lookup_refused(victim, "earnings", earning.amount, http_method="GET")

	def test_website_user_cannot_read_additional_salary(self):
		"""A customer portal user is signed in and still must not see payroll amounts."""
		victim, _attacker, _hr = self._make_additional_salary_parties()
		deduction = get_additional_salary(
			victim,
			amount=6161,
			component="Portal Deduction",
			component_type="Deduction",
			is_recurring=0,
		)
		if not frappe.db.exists("Role", "Customer"):
			frappe.get_doc({
				"doctype": "Role",
				"role_name": "Customer",
				"desk_access": 0,
			}).insert(ignore_permissions=True)
		user = self._ensure_user(
			"test_ads_portal@salary.com",
			["Customer"],
			user_type="Website User",
		)
		frappe.set_user(user)
		self.assertNotEqual(frappe.session.user, "Guest")
		self.assertFalse(frappe.has_permission("Additional Salary", "read"))
		self._assert_lookup_refused(victim, "deductions", deduction.amount, http_method="GET")

	def test_employee_can_read_only_own_additional_salary(self):
		"""The employee argument that is returned must be the caller's own record."""
		victim, attacker, _hr = self._make_additional_salary_parties()
		get_additional_salary(victim, amount=4242, component="Victim Earning")
		own = get_additional_salary(attacker, amount=2222, component="Own Earning")
		attacker_user = frappe.db.get_value("Employee", attacker, "user_id")
		frappe.set_user(attacker_user)
		_components, details = _call_additional_salary_lookup(
			attacker, own.from_date, own.to_date, "earnings", http_method="GET"
		)
		self.assertTrue(details)
		self._assert_rows_belong_to(details, attacker, 2222)
		self.assertFalse(any(frappe.utils.flt(row.get("amount")) == 4242 for row in details))

	def test_hr_user_can_read_any_employee_additional_salary(self):
		"""HR User keeps the whitelisted lookup, for the employee that was requested."""
		victim, attacker, hr_user = self._make_additional_salary_parties()
		get_additional_salary(attacker, amount=2222, component="Other Earning")
		victim_row = get_additional_salary(victim, amount=4242, component="Victim HR Earning")
		frappe.set_user(hr_user)
		self.assertTrue(frappe.has_permission("Additional Salary", "read"))
		_components, details = _call_additional_salary_lookup(
			victim, victim_row.from_date, victim_row.to_date, "earnings", http_method="GET"
		)
		self._assert_rows_belong_to(details, victim, 4242)
		self.assertFalse(any(frappe.utils.flt(row.get("amount")) == 2222 for row in details))

	def _make_additional_salary_parties(self):
		frappe.set_user("Administrator")
		victim = make_employee("test_ads_victim@salary.com")
		attacker = make_employee("test_ads_attacker@salary.com")
		for employee in (victim, attacker):
			frappe.db.set_value("Employee", employee, "relieving_date", add_days(nowdate(), 1800))
		make_salary_structure(
			"Test Salary Structure Additional Salary", "Monthly", employee=victim
		)
		make_salary_structure(
			"Test Salary Structure Additional Salary", "Monthly", employee=attacker
		)
		hr_user = self._ensure_user("test_ads_hr@salary.com", ["HR User"])
		return victim, attacker, hr_user

	def _ensure_user(self, email, roles, user_type="System User"):
		if frappe.db.exists("User", email):
			user = frappe.get_doc("User", email)
			user.user_type = user_type
			user.enabled = 1
			existing = {row.role for row in user.roles}
			for role in roles:
				if role not in existing:
					user.append("roles", {"role": role})
			user.save(ignore_permissions=True)
			return user.name
		user = frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": email.split("@")[0],
			"send_welcome_email": 0,
			"user_type": user_type,
			"roles": [{"doctype": "Has Role", "role": role} for role in roles],
		})
		user.insert(ignore_permissions=True)
		return user.name

	def _assert_lookup_refused(self, employee, component_type, forbidden_amount, http_method):
		start_date = add_days(nowdate(), -10)
		end_date = add_days(nowdate(), 10)
		before = frappe.db.count("Additional Salary")
		refused = False
		result = None
		try:
			result = _call_additional_salary_lookup(
				employee, start_date, end_date, component_type, http_method=http_method
			)
		except frappe.PermissionError:
			refused = True
		self.assertEqual(frappe.db.count("Additional Salary"), before)
		self.assertTrue(
			refused,
			"lookup returned additional salary rows for {0}: {1}".format(employee, result),
		)
		self.assertIsNone(result)
		if result:
			for row in result[1]:
				self.assertNotEqual(frappe.utils.flt(row.get("amount")), frappe.utils.flt(forbidden_amount))

	def _assert_rows_belong_to(self, details, employee, amount):
		self.assertTrue(details)
		seen_amount = False
		for row in details:
			self.assertEqual(frappe.db.get_value("Additional Salary", row["name"], "employee"), employee)
			self.assertEqual(row.get("component"), frappe.db.get_value("Additional Salary", row["name"], "salary_component"))
			self.assertIn("amount", row)
			self.assertIn("type", row)
			if frappe.utils.flt(row.get("amount")) == frappe.utils.flt(amount):
				seen_amount = True
		self.assertTrue(seen_amount)

	def test_recurring_additional_salary(self):
		amount = 0
		salary_component = None
		emp_id = make_employee("test_additional@salary.com")
		frappe.db.set_value("Employee", emp_id, "relieving_date", add_days(nowdate(), 1800))
		salary_structure = make_salary_structure("Test Salary Structure Additional Salary", "Monthly", employee=emp_id)
		add_sal = get_additional_salary(emp_id)
		
		ss = make_employee_salary_slip("test_additional@salary.com", "Monthly", salary_structure=salary_structure.name)
		for earning in ss.earnings:
			if earning.salary_component == "Recurring Salary Component":
				amount = earning.amount
				salary_component = earning.salary_component

		self.assertEqual(amount, add_sal.amount)
		self.assertEqual(salary_component, add_sal.salary_component)

def get_additional_salary(emp_id, amount=5000, component="Recurring Salary Component",
	component_type="Earning", is_recurring=1):
	create_salary_component(component, type=component_type)
	add_sal = frappe.new_doc("Additional Salary")
	add_sal.employee = emp_id
	add_sal.company = frappe.db.get_value("Employee", emp_id, "company")
	add_sal.salary_component = component
	add_sal.is_recurring = is_recurring
	add_sal.from_date = add_days(nowdate(), -50)
	add_sal.to_date = add_days(nowdate(), 180)
	if not is_recurring:
		add_sal.payroll_date = nowdate()
	add_sal.amount = amount
	add_sal.currency = erpnext.get_default_currency()
	add_sal.save()
	add_sal.submit()

	return add_sal

LOOKUP_METHOD = (
	"erpnext.payroll.doctype.additional_salary.additional_salary.get_additional_salary_component"
)

def _call_additional_salary_lookup(employee, start_date, end_date, component_type, http_method="GET"):
	"""Dispatch the lookup the way /api/method does, after the session user is set."""
	from frappe.handler import execute_cmd

	previous_request = getattr(frappe.local, "request", None)
	previous_form_dict = getattr(frappe.local, "form_dict", None)
	frappe.local.form_dict = frappe._dict({
		"cmd": LOOKUP_METHOD,
		"employee": employee,
		"start_date": str(start_date),
		"end_date": str(end_date),
		"component_type": component_type,
	})
	frappe.local.request = frappe._dict(method=http_method)
	try:
		return execute_cmd(LOOKUP_METHOD)
	finally:
		frappe.local.request = previous_request
		frappe.local.form_dict = previous_form_dict
