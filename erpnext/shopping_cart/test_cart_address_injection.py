# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from __future__ import unicode_literals

import unittest

import frappe
from frappe.utils import cint
from erpnext.accounts.custom.address import get_shipping_address
from erpnext.shopping_cart.cart import (
	add_new_address,
	get_address_docs,
	get_billing_addresses,
	get_shipping_addresses,
)
from frappe.contacts.doctype.address.address import address_query, get_default_address


class TestCartAddressInjection(unittest.TestCase):
	"""Caller-supplied party links must not be stored by the cart address method.

	These tests fail while add_new_address saves the document it is given with
	permissions ignored. They pass when an address saved for the signed-in user
	is linked only to that user's own customer, and links to any other party
	or a company-address flag are not stored.
	"""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = frappe.db.get_value("Company", {}, "name")
		self.assertTrue(self.company, "before_tests should create a company")
		self.country = frappe.db.get_value("Company", self.company, "country")
		self.customer_group = self._leaf("Customer Group")
		self.territory = self._leaf("Territory")
		self.supplier_group = self._leaf("Supplier Group")
		self.gender = frappe.db.get_value("Gender", {}, "name")
		self.assertTrue(self.gender)

		self._disable_shopping_cart()

		self.victim_customer = self._customer("Victim Customer For Address Injection")
		self.supplier = self._supplier("Victim Supplier For Address Injection")
		self.employee = self._employee("Victim Employee For Address Injection")

		self.attacker = self._website_user("cart-address-attacker@example.com")
		self.victim_user = self._website_user("cart-address-victim@example.com")
		self._link_user_to_customer(self.victim_user, self.victim_customer, "Victim")

		self.own_customer = self._customer("Attacker Own Customer For Address Injection")
		self.own_user = self._website_user("cart-address-own-customer@example.com")
		self._link_user_to_customer(self.own_user, self.own_customer, "Attacker")

		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		self._delete_attack_addresses()

	def test_attacker_has_no_address_create_permission(self):
		frappe.set_user(self.attacker)
		self.assertFalse(frappe.has_permission("Address", "create"))
		self.assertEqual(
			cint(frappe.db.get_value("Shopping Cart Settings", None, "enabled")), 0
		)

	def test_foreign_customer_shipping_address_is_not_stored(self):
		line = self._line("shipping-customer")
		self._attempt(self.attacker, self._payload(
			line, "Shipping",
			[{"link_doctype": "Customer", "link_name": self.victim_customer}],
		))
		self._assert_not_linked(line, "Customer", self.victim_customer)
		self.assertFalse(self._addresses_with_line(line))
		self._assert_absent_from_victim_cart(line, "Shipping")
		self._assert_absent_from_staff_address_query(line, "Customer", self.victim_customer)

	def test_foreign_customer_billing_address_is_not_stored(self):
		line = self._line("billing-customer")
		self._attempt(self.attacker, self._payload(
			line, "Billing",
			[{"link_doctype": "Customer", "link_name": self.victim_customer}],
		))
		self._assert_not_linked(line, "Customer", self.victim_customer)
		self.assertFalse(self._addresses_with_line(line))
		self._assert_absent_from_victim_cart(line, "Billing")

	def test_supplier_link_is_not_stored(self):
		line = self._line("supplier")
		self._attempt(self.attacker, self._payload(
			line, "Shipping",
			[{"link_doctype": "Supplier", "link_name": self.supplier}],
		))
		self._assert_not_linked(line, "Supplier", self.supplier)
		self.assertFalse(self._addresses_with_line(line))

	def test_employee_link_is_not_stored(self):
		line = self._line("employee")
		self._attempt(self.attacker, self._payload(
			line, "Shipping",
			[{"link_doctype": "Employee", "link_name": self.employee}],
		))
		self._assert_not_linked(line, "Employee", self.employee)
		self.assertFalse(self._addresses_with_line(line))

	def test_company_address_flag_and_link_are_not_stored(self):
		line = self._line("company")
		self._attempt(self.attacker, self._payload(
			line, "Office",
			[{"link_doctype": "Company", "link_name": self.company}],
			company_address=1,
		))
		self._assert_not_linked(line, "Company", self.company)
		self.assertFalse(self._addresses_with_line(line))
		self._assert_not_a_company_address(line)

	def test_json_string_payload_is_not_stored(self):
		"""The whitelisted method parses a JSON string before it builds the document."""
		line = self._line("json-string")
		payload = frappe.as_json(self._payload(
			line, "Shipping",
			[{"link_doctype": "Customer", "link_name": self.victim_customer}],
		))
		self.assertTrue(isinstance(payload, str))
		self._attempt(self.attacker, payload)
		self._assert_not_linked(line, "Customer", self.victim_customer)
		self.assertFalse(self._addresses_with_line(line))

	def test_mixed_links_keep_only_the_callers_customer(self):
		"""A user who already has a customer may store an address for that customer only.

		The saved document's links must be that customer even when the submitted
		document also names another customer, a supplier, an employee, and the company.
		"""
		line = self._line("mixed")
		self._attempt(self.own_user, self._payload(
			line, "Shipping",
			[
				{"link_doctype": "Customer", "link_name": self.victim_customer},
				{"link_doctype": "Customer", "link_name": self.own_customer},
				{"link_doctype": "Supplier", "link_name": self.supplier},
				{"link_doctype": "Employee", "link_name": self.employee},
				{"link_doctype": "Company", "link_name": self.company},
			],
			company_address=1,
		))

		stored = self._addresses_with_line(line)
		for name in stored:
			links = self._links(name)
			self.assertEqual(links, [("Customer", self.own_customer)])
			self.assertFalse(cint(frappe.db.get_value(
				"Address", name, "is_your_company_address"
			)))

		self._assert_not_linked(line, "Customer", self.victim_customer)
		self._assert_not_linked(line, "Supplier", self.supplier)
		self._assert_not_linked(line, "Employee", self.employee)
		self._assert_not_linked(line, "Company", self.company)
		self._assert_absent_from_victim_cart(line, "Shipping")
		self._assert_not_a_company_address(line)

	def _attempt(self, user, payload):
		frappe.set_user(user)
		self.assertFalse(frappe.has_permission("Address", "create"))
		self.assertEqual(
			cint(frappe.db.get_value("Shopping Cart Settings", None, "enabled")), 0
		)
		try:
			add_new_address(payload)
		except Exception:
			pass
		finally:
			frappe.set_user("Administrator")

	def _assert_not_linked(self, line, link_doctype, link_name):
		for name in self._addresses_with_line(line):
			self.assertNotIn((link_doctype, link_name), self._links(name))

	def _assert_absent_from_victim_cart(self, line, address_type):
		frappe.set_user(self.victim_user)
		try:
			if address_type == "Shipping":
				listed = get_shipping_addresses()
			else:
				listed = get_billing_addresses()
			party = frappe.get_doc("Customer", self.victim_customer)
			docs = get_address_docs(party=party)
		finally:
			frappe.set_user("Administrator")

		attack_names = set(self._addresses_with_line(line))
		listed_names = [row.get("name") for row in listed]
		for name in attack_names:
			self.assertNotIn(name, listed_names)
		for doc in docs:
			self.assertNotEqual(doc.address_line1, line)

	def _assert_absent_from_staff_address_query(self, line, link_doctype, link_name):
		frappe.set_user("Administrator")
		rows = address_query(
			"Address", line, "name", 0, 20,
			{"link_doctype": link_doctype, "link_name": link_name},
		)
		for row in rows or []:
			address_line = frappe.db.get_value("Address", row[0], "address_line1")
			self.assertNotEqual(address_line, line)

	def _assert_not_a_company_address(self, line):
		default_name = get_default_address("Company", self.company)
		if default_name:
			self.assertNotEqual(
				frappe.db.get_value("Address", default_name, "address_line1"), line
			)
		shipping = get_shipping_address(self.company)
		if shipping:
			self.assertNotEqual(
				frappe.db.get_value("Address", shipping[0], "address_line1"), line
			)

	def _payload(self, line, address_type, links, company_address=0):
		return {
			"doctype": "Address",
			"address_title": "Injected",
			"address_type": address_type,
			"address_line1": line,
			"city": "Injected City",
			"country": self.country,
			"is_primary_address": 1,
			"is_shipping_address": 1,
			"is_your_company_address": company_address,
			"links": links,
		}

	def _line(self, kind):
		return "Injected cart address {0}".format(kind)

	def _addresses_with_line(self, line):
		return frappe.get_all(
			"Address", filters={"address_line1": line}, pluck="name"
		)

	def _links(self, address_name):
		rows = frappe.get_all(
			"Dynamic Link",
			filters={"parent": address_name, "parenttype": "Address"},
			fields=["link_doctype", "link_name"],
		)
		return [(row.link_doctype, row.link_name) for row in rows]

	def _disable_shopping_cart(self):
		settings = frappe.get_doc("Shopping Cart Settings")
		settings.enabled = 0
		settings.enable_checkout = 0
		settings.flags.ignore_permissions = True
		settings.save()

	def _leaf(self, doctype):
		name = frappe.db.get_value(doctype, {"is_group": 0}, "name")
		self.assertTrue(name, "missing a non-group {0}".format(doctype))
		return name

	def _customer(self, customer_name):
		existing = frappe.db.exists("Customer", {"customer_name": customer_name})
		if existing:
			return existing
		doc = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": customer_name,
			"customer_type": "Individual",
			"customer_group": self.customer_group,
			"territory": self.territory,
		})
		doc.flags.ignore_permissions = True
		doc.insert()
		return doc.name

	def _supplier(self, supplier_name):
		existing = frappe.db.exists("Supplier", {"supplier_name": supplier_name})
		if existing:
			return existing
		doc = frappe.get_doc({
			"doctype": "Supplier",
			"supplier_name": supplier_name,
			"supplier_group": self.supplier_group,
			"supplier_type": "Company",
		})
		doc.flags.ignore_permissions = True
		doc.insert()
		return doc.name

	def _employee(self, employee_name):
		existing = frappe.db.exists("Employee", {"employee_name": employee_name})
		if existing:
			return existing
		doc = frappe.get_doc({
			"doctype": "Employee",
			"first_name": employee_name,
			"gender": self.gender,
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"company": self.company,
			"status": "Active",
		})
		doc.flags.ignore_permissions = True
		doc.insert()
		return doc.name

	def _website_user(self, email):
		if frappe.db.exists("User", email):
			user = frappe.get_doc("User", email)
		else:
			user = frappe.get_doc({
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"user_type": "Website User",
				"send_welcome_email": 0,
			})
			user.flags.ignore_permissions = True
			user.insert()
		self.assertEqual(user.user_type, "Website User")
		self.assertFalse(user.has_desk_access())
		return user.name

	def _link_user_to_customer(self, email, customer, first_name):
		# Creating a user also creates a contact for that email. Attach the
		# customer to that contact so the cart can resolve the party.
		contact_name = frappe.db.get_value("Contact Email", {"email_id": email}, "parent")
		if contact_name:
			contact = frappe.get_doc("Contact", contact_name)
		else:
			contact = frappe.get_doc({
				"doctype": "Contact",
				"first_name": first_name,
				"email_ids": [{"email_id": email, "is_primary": 1}],
			})
		already_linked = any(
			link.link_doctype == "Customer" and link.link_name == customer
			for link in (contact.links or [])
		)
		if not already_linked:
			contact.append("links", {"link_doctype": "Customer", "link_name": customer})
		contact.flags.ignore_permissions = True
		if contact.get("__islocal"):
			contact.insert()
		else:
			contact.save()
		return contact.name

	def _delete_attack_addresses(self):
		names = frappe.get_all(
			"Address",
			filters={"address_line1": ("like", "Injected cart address%")},
			pluck="name",
		)
		for name in names:
			frappe.delete_doc("Address", name, force=1, ignore_permissions=True)
