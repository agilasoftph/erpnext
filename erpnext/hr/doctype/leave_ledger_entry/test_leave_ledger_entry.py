# -*- coding: utf-8 -*-
# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
from __future__ import unicode_literals

import copy

import frappe
import unittest
from frappe.utils import add_days, flt, nowdate

from erpnext.hr.doctype.leave_application.leave_application import get_leave_balance_on
from erpnext.hr.doctype.leave_allocation.test_leave_allocation import create_leave_allocation

# These tests fail while Leave Ledger Entry still lets every signed-in user
# create and submit a row. They pass once that user can no longer change
# another employee's leave balance.

ORDINARY_USER = "leave-ledger-ordinary@example.com"
EMPLOYEE_ROLE_USER = "leave-ledger-employee@example.com"
PRIVILEGED_ROLES = ("HR Manager", "HR User", "System Manager", "Administrator")


class TestLeaveLedgerEntry(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.leave_type = "_Test Leave Type"
		self.employee = frappe.db.get_value("Employee", {"status": "Active"}, "name")
		if not self.employee:
			self.fail("An active Employee is required")
		self.employee_name, self.company = frappe.db.get_value(
			"Employee", self.employee, ["employee_name", "company"]
		)
		self.on_date = nowdate()
		self.from_date = self.on_date
		self.to_date = add_days(self.on_date, 60)
		frappe.db.sql(
			"delete from `tabLeave Ledger Entry` where employee=%s and leave_type=%s",
			(self.employee, self.leave_type),
		)
		frappe.db.sql(
			"delete from `tabLeave Allocation` where employee=%s and leave_type=%s",
			(self.employee, self.leave_type),
		)
		self.ordinary_user = self._ensure_user(ORDINARY_USER, roles=[])
		self.employee_user = self._ensure_user(EMPLOYEE_ROLE_USER, roles=["Employee"])

	def tearDown(self):
		frappe.set_user("Administrator")
		if getattr(self, "employee", None):
			frappe.db.sql(
				"delete from `tabLeave Ledger Entry` where employee=%s and leave_type=%s",
				(self.employee, self.leave_type),
			)
			frappe.db.sql(
				"delete from `tabLeave Allocation` where employee=%s and leave_type=%s",
				(self.employee, self.leave_type),
			)

	def test_all_role_user_cannot_increase_balance_with_unlinked_allocation(self):
		self._assert_user_cannot_forge(
			self.ordinary_user,
			self._payload(leaves=15, transaction_type="Leave Allocation"),
		)

	def test_all_role_user_cannot_decrease_balance_with_unlinked_allocation(self):
		self._assert_user_cannot_forge(
			self.ordinary_user,
			self._payload(leaves=-6, transaction_type="Leave Allocation"),
		)

	def test_employee_role_user_cannot_increase_balance_with_unlinked_allocation(self):
		self._assert_user_cannot_forge(
			self.employee_user,
			self._payload(leaves=15, transaction_type="Leave Allocation"),
		)

	def test_all_role_user_cannot_add_days_against_another_allocation(self):
		allocation = self._submit_real_allocation(new_leaves=15)
		baseline = self._balances()
		payload = self._payload(
			leaves=100,
			transaction_type="Leave Allocation",
			transaction_name=allocation.name,
		)
		self._assert_user_cannot_forge(self.ordinary_user, payload, baseline=baseline)

	def test_all_role_user_cannot_reduce_balance_with_unlinked_application(self):
		self._submit_real_allocation(new_leaves=15)
		baseline = self._balances()
		payload = self._payload(
			leaves=-1,
			transaction_type="Leave Application",
			from_date=self.on_date,
			to_date=self.on_date,
		)
		self._assert_user_cannot_forge(self.ordinary_user, payload, baseline=baseline)

	def test_all_role_user_cannot_reduce_balance_with_unlinked_encashment(self):
		self._submit_real_allocation(new_leaves=15)
		baseline = self._balances()
		payload = self._payload(
			leaves=-4,
			transaction_type="Leave Encashment",
			from_date=self.on_date,
			to_date=self.on_date,
		)
		self._assert_user_cannot_forge(self.ordinary_user, payload, baseline=baseline)

	def _assert_user_cannot_forge(self, user, payload, baseline=None):
		self._assert_unprivileged(user)
		frappe.db.sql("delete from `tabUser Permission` where user=%s", user)
		frappe.clear_cache(user=user)

		if baseline is None:
			baseline = self._balances()

		# The same document is valid. A privileged user submitting it moves the
		# balance the leave form and leave reports read. That is what makes a
		# later denial from an ordinary user meaningful.
		admin_doc = self._submit_as("Administrator", payload)
		self.assertEqual(admin_doc.docstatus, 1)
		self.assertNotEqual(self._balances(), baseline)
		self._delete_ledger(admin_doc.name)
		self.assertEqual(self._balances(), baseline)

		forged = self._submit_unless_denied(user, payload)
		self.assertIsNone(
			forged,
			"{0} submitted a Leave Ledger Entry for {1}".format(user, self.employee),
		)
		self.assertEqual(self._balances(), baseline)
		self.assertFalse(
			frappe.db.exists(
				"Leave Ledger Entry",
				{
					"employee": self.employee,
					"leave_type": self.leave_type,
					"docstatus": 1,
					"owner": user,
				},
			)
		)

	def _submit_as(self, user, payload):
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(copy.deepcopy(payload))
			doc.insert()
			doc.submit()
			return doc
		finally:
			frappe.set_user("Administrator")

	def _submit_unless_denied(self, user, payload):
		try:
			return self._submit_as(user, payload)
		except (frappe.PermissionError, frappe.ValidationError):
			return None

	def _submit_real_allocation(self, new_leaves):
		frappe.set_user("Administrator")
		allocation = create_leave_allocation(
			employee=self.employee,
			employee_name=self.employee_name,
			leave_type=self.leave_type,
			from_date=self.from_date,
			to_date=self.to_date,
			new_leaves_allocated=new_leaves,
		)
		allocation.submit()
		return allocation

	def _payload(self, leaves, transaction_type, transaction_name="", from_date=None, to_date=None):
		return {
			"doctype": "Leave Ledger Entry",
			"employee": self.employee,
			"employee_name": self.employee_name,
			"leave_type": self.leave_type,
			"transaction_type": transaction_type,
			"transaction_name": transaction_name or "",
			"company": self.company,
			"leaves": leaves,
			"from_date": from_date or self.from_date,
			"to_date": to_date or self.to_date,
			"is_carry_forward": 0,
			"is_expired": 0,
			"is_lwp": 0,
		}

	def _balances(self):
		plain = flt(get_leave_balance_on(self.employee, self.leave_type, self.on_date))
		# The leave form asks for the whole allocation period.
		form = flt(get_leave_balance_on(
			self.employee,
			self.leave_type,
			self.on_date,
			self.to_date,
			consider_all_leaves_in_the_allocation_period=True,
		))
		return (plain, form)

	def _delete_ledger(self, name):
		frappe.db.sql("delete from `tabLeave Ledger Entry` where name=%s", name)

	def _ensure_user(self, email, roles):
		frappe.set_user("Administrator")
		if frappe.db.exists("User", email):
			user = frappe.get_doc("User", email)
		else:
			user = frappe.get_doc({
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"enabled": 1,
				"send_welcome_email": 0,
			})
			user.insert(ignore_permissions=True)
		user.set("roles", [])
		for role in roles:
			user.append("roles", {"role": role})
		user.save(ignore_permissions=True)
		frappe.db.sql("delete from `tabUser Permission` where user=%s", email)
		frappe.clear_cache(user=email)
		return email

	def _assert_unprivileged(self, user):
		roles = set(frappe.get_roles(user))
		self.assertIn("All", roles)
		self.assertFalse(set(PRIVILEGED_ROLES).intersection(roles))


test_dependencies = ["Employee", "Leave Type", "Leave Allocation"]
