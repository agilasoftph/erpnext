# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from __future__ import unicode_literals

import json
import unittest

import frappe
from frappe.handler import is_whitelisted
from frappe.utils import flt

from erpnext.accounts.dashboard_chart_source.account_balance_timeline.account_balance_timeline import get
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry


CASH = "_Test Cash - _TC"
BANK = "_Test Bank - _TC"
COMPANY = "_Test Company"
# Distinct from the small amounts other account tests post, so a returned
# series can be told apart from an empty one.
PROBE_AMOUNT = 424242.55


class TestAccountBalanceTimelineAuthorization(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.employee = self._ensure_user(
			"balance-chart-employee@example.com", ["Employee"])
		self.customer = self._ensure_user(
			"balance-chart-customer@example.com", ["Customer"])
		self.accounts_user = self._ensure_user(
			"balance-chart-accounts@example.com", ["Accounts User"])
		self.restricted_user = self._ensure_user(
			"balance-chart-restricted@example.com", ["Accounts User"])
		make_journal_entry(CASH, BANK, PROBE_AMOUNT, submit=True)
		self.chart_name = self._ensure_chart()
		self._allow_only(self.restricted_user, "Account", BANK)
		self.admin_cash_series = self._series(CASH)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_guest_cannot_invoke_balance_chart(self):
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, is_whitelisted, get)

	def test_users_without_general_ledger_read_are_rejected(self):
		"""A signed-in user who cannot read GL Entry must not receive balances.

		The unsaved chart is passed the way the chart wrapper forwards it
		(`no_cache`), with the cash account in the chart's filters and a
		different account in the separate filters argument. Authorizing one
		of those accounts and then summing the other must not succeed.
		"""
		for user in (self.employee, self.customer):
			frappe.set_user(user)
			self.assertRaises(
				frappe.PermissionError,
				lambda: frappe.get_list("GL Entry", filters={"account": CASH}, fields=["name"]))
			with self.assertRaises(frappe.PermissionError):
				get(
					chart=self._chart_json(CASH),
					filters=self._filters_json(BANK),
					no_cache=1,
				)

	def test_saved_chart_filters_cannot_select_an_unreadable_account(self):
		"""Request filters override the saved chart. The account that is summed
		has to be the account that was authorized, and a user without GL Entry
		read is authorized for neither account.

		Updating the chart's last sync time before the read is refused is a
		failure, including when a permission check runs and then the ledger
		query uses a different account than the one that was checked.
		"""
		frappe.set_user("Administrator")
		before = frappe.db.get_value("Dashboard Chart", self.chart_name, "last_synced_on")
		frappe.set_user(self.employee)
		with self.assertRaises(frappe.PermissionError):
			get(chart_name=self.chart_name, filters=self._filters_json(CASH))
		frappe.set_user("Administrator")
		after = frappe.db.get_value("Dashboard Chart", self.chart_name, "last_synced_on")
		self.assertEqual(before, after)

	def test_user_permission_follows_the_account_being_summed(self):
		"""The saved chart names the bank account this user may read. The
		request filters name cash. The cash balance must not come back.
		"""
		self.assertTrue(any(flt(value) for value in self.admin_cash_series))
		frappe.set_user(self.restricted_user)
		try:
			result = get(chart_name=self.chart_name, filters=self._filters_json(CASH))
		except frappe.PermissionError:
			return
		self.assertNotEqual(result["datasets"][0]["values"], self.admin_cash_series)

	def test_accounts_user_still_receives_the_balance(self):
		frappe.set_user("Administrator")
		expected = self._series(CASH)
		frappe.set_user(self.accounts_user)
		result = get(chart=self._chart_json(CASH), no_cache=1)
		self.assertEqual(result["datasets"][0]["name"], CASH)
		self.assertEqual(result["datasets"][0]["values"], expected)

	def _series(self, account):
		result = get(chart=self._chart_json(account), no_cache=1)
		return result["datasets"][0]["values"]

	def _chart_json(self, account):
		return json.dumps({
			"timespan": "Last Year",
			"time_interval": "Monthly",
			"filters_json": self._filters_json(account),
		})

	def _filters_json(self, account):
		return json.dumps({"account": account, "company": COMPANY})

	def _ensure_user(self, email, roles):
		if frappe.db.exists("User", email):
			user = frappe.get_doc("User", email)
			user.set("roles", [])
		else:
			user = frappe.get_doc({
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
			})
		for role in roles:
			user.append("roles", {"role": role})
		user.flags.ignore_permissions = True
		user.save()
		return user.name

	def _ensure_chart(self):
		name = "Account Balance Timeline Auth Probe"
		if frappe.db.exists("Dashboard Chart", name):
			chart = frappe.get_doc("Dashboard Chart", name)
		else:
			chart = frappe.new_doc("Dashboard Chart")
			chart.chart_name = name
		chart.chart_type = "Custom"
		chart.timeseries = 1
		chart.timespan = "Last Year"
		chart.time_interval = "Monthly"
		chart.filters_json = self._filters_json(BANK)
		chart.flags.ignore_permissions = True
		chart.save()
		return chart.name

	def _allow_only(self, user, doctype, value):
		frappe.db.delete("User Permission", {"user": user, "allow": doctype})
		permission = frappe.get_doc({
			"doctype": "User Permission",
			"user": user,
			"allow": doctype,
			"for_value": value,
		})
		permission.flags.ignore_permissions = True
		permission.insert()
		frappe.clear_cache(user=user)
