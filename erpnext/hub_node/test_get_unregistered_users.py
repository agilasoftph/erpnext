# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Signed-in users must not learn other accounts' login names from the marketplace listing.

These tests fail while get_unregistered_users is callable by any logged-in user and
returns enabled User names from a permission-bypassing query. They pass when that
method refuses the caller or returns only names the caller can already read through
the permission-aware User list.
"""

from __future__ import unicode_literals

import frappe
import unittest

from frappe.handler import execute_cmd

CUSTOMER_EMAIL = "customer.enum@example.com"
EMPLOYEE_EMAIL = "employee.enum@example.com"
METHOD = "erpnext.hub_node.api.get_unregistered_users"


class TestGetUnregisteredUsers(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		_ensure_user(CUSTOMER_EMAIL, user_type="Website User", roles=["Customer"])
		_ensure_user(EMPLOYEE_EMAIL, user_type="System User", roles=["Employee"])
		# The employee is enabled and is not a hub user, so the unfiltered query includes them.
		self.assertEqual(frappe.db.get_value("User", EMPLOYEE_EMAIL, "enabled"), 1)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_signed_in_user_without_user_read_cannot_list_other_login_names(self):
		"""A website customer calling the marketplace method must not receive other login emails."""
		permitted = _permission_aware_user_names(CUSTOMER_EMAIL)
		self.assertNotIn(EMPLOYEE_EMAIL, permitted)

		returned = _call_unregistered_users(CUSTOMER_EMAIL)
		self.assertNotIn(
			EMPLOYEE_EMAIL,
			returned,
			"get_unregistered_users returned a login name the caller cannot read on User",
		)
		self.assertTrue(
			set(returned).issubset(set(permitted)),
			"get_unregistered_users returned login names outside the permission-aware User list: {0}".format(
				sorted(set(returned) - set(permitted))
			),
		)

	def test_system_user_without_user_read_cannot_list_other_login_names(self):
		"""The same listing is denied to an enabled desk user who is not allowed to read User."""
		# Employee can sign in, but User DocPerm grants read only to System Manager.
		permitted = _permission_aware_user_names(EMPLOYEE_EMAIL)
		self.assertNotIn(CUSTOMER_EMAIL, permitted)

		returned = _call_unregistered_users(EMPLOYEE_EMAIL)
		self.assertNotIn(CUSTOMER_EMAIL, returned)
		self.assertTrue(set(returned).issubset(set(permitted)))


def _call_unregistered_users(user):
	"""Invoke the method the way /api/method does: whitelist check, then the function."""
	frappe.set_user(user)
	frappe.local.form_dict = frappe._dict()
	previous_request = getattr(frappe.local, "request", None)
	frappe.local.request = frappe._dict(method="GET")
	try:
		try:
			result = execute_cmd(METHOD)
		except frappe.PermissionError:
			return []
	finally:
		frappe.local.request = previous_request
	return list(result or [])


def _permission_aware_user_names(user):
	"""Names frappe.get_list returns for this user. Permission errors mean none."""
	frappe.set_user(user)
	try:
		rows = frappe.get_list("User", filters={"enabled": 1}, fields=["name"], limit_page_length=0)
	except frappe.PermissionError:
		return []
	return [row.name for row in rows]


def _ensure_role(role, desk_access):
	if frappe.db.exists("Role", role):
		return
	role_doc = frappe.get_doc({
		"doctype": "Role",
		"role_name": role,
		"desk_access": desk_access,
	})
	role_doc.insert(ignore_permissions=True)


def _ensure_user(email, user_type, roles):
	for role in roles:
		_ensure_role(role, desk_access=0 if user_type == "Website User" else 1)

	if frappe.db.exists("User", email):
		doc = frappe.get_doc("User", email)
		doc.enabled = 1
		doc.user_type = user_type
		doc.save(ignore_permissions=True)
		return doc

	doc = frappe.get_doc({
		"doctype": "User",
		"email": email,
		"first_name": email.split("@")[0],
		"enabled": 1,
		"send_welcome_email": 0,
		"user_type": user_type,
		"roles": [{"role": role} for role in roles],
	})
	doc.flags.no_welcome_mail = True
	doc.insert(ignore_permissions=True)
	return doc
