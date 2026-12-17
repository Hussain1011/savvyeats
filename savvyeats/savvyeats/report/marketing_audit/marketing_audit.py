# Copyright (c) 2026, Nouman and contributors
# For license information, please see license.txt

"""Marketing Audit: the app's acquisition and subscription figures in one place.

Four views, all for a date range (default from 1 November 2025):

* Summary: signups, users who started / reached payment / paid, and the gateway
  payments. App installs are not in the CRM (they live in the App Store and Play
  consoles); the summary says so and gives the push-token count as a proxy.
* Funnel: users reaching each screen of the subscription builder. The app does not
  log screen views, so the screen is inferred from what the user's draft order holds,
  the same way Subscription Funnel Analysis does. A user counts once, at the furthest
  screen any of their orders created in the range reached.
* Orders: the Subscription Report's order export (date, plan, duration, value).
* Cancellations: cancelled subscriptions and cancelled orders, by date and plan.

"Users" are people, not orders: an order is attributed to its customer's linked app
user, else to its customer (staff-made orders), else to the user who created the
draft (app drafts sit on the "Online Customer" placeholder until payment).
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

from savvyeats.savvyeats.report.subscription_funnel_analysis.subscription_funnel_analysis import get_last_step
from savvyeats.savvyeats.report.subscription_report import subscription_report

DEFAULT_FROM_DATE = "2025-11-01"
ONLINE_CUSTOMER = "Online Customer"

# Screens of the app's subscription builder, in order. `level` is the funnel step
# (subscription_funnel_analysis.get_last_step) a user must have completed to have
# reached the screen: completing Plan Selection (step 2) takes them to Duration.
SCREENS = [
	(1, "Plan Selection"),
	(2, "Duration (Phase) Selection"),
	(3, "Delivery Days"),
	(4, "Package (Meals) Selection"),
	(5, "Starting Day & Time Slot"),
	(6, "Allergens"),
	(7, "Dish Selection"),
	(8, "Contact Information"),
	(9, "Delivery Address"),
	(10, "Payment"),
	(11, "Paid / Subscribed"),
]
PAYMENT_LEVEL = 10
PAID_LEVEL = 11


def execute(filters=None):
	filters = frappe._dict(filters or {})
	filters.from_date = getdate(filters.get("from_date") or DEFAULT_FROM_DATE)
	filters.to_date = getdate(filters.get("to_date") or today())
	if filters.from_date > filters.to_date:
		frappe.throw(_("From Date cannot be after To Date."))

	view = filters.get("view") or "Summary"
	if view == "Orders":
		return subscription_report.execute(dict(filters, view="Orders"))
	if view == "Cancellations":
		return cancellations_view(filters)

	levels = user_levels(filters)
	if view == "Funnel":
		return funnel_view(levels)
	return summary_view(filters, levels)


# --- users and how far they got ---------------------------------------------


def app_orders(filters):
	"""App orders (drafts included) created in the range, with what the funnel needs."""
	locked = "so.locked_amount" if frappe.db.has_column("Sales Order", "locked_amount") else "0"
	return frappe.db.sql(
		"""
		SELECT
			so.name, so.customer, so.owner, so.docstatus, so.dish_plan, so.dish_plan_pricing,
			so.period_type, so.period_count, so.delivery_days, so.start_date,
			so.delivery_time_slot, so.contact_person_name,
			COALESCE(so.rounded_total, 0) AS rounded_total, COALESCE(so.grand_total, 0) AS grand_total,
			{locked} AS locked_amount,
			c.user AS customer_user,
			(SELECT COUNT(*) FROM `tabSales Order Item` WHERE parent = so.name) AS item_count,
			(SELECT COUNT(*) FROM `tabSales Order Delivery Days` WHERE parent = so.name) AS delivery_dates_count,
			(SELECT COUNT(*) FROM `tabSales Order Meals` WHERE parent = so.name) AS meals_count,
			(SELECT COUNT(*) FROM `tabSales Order Allergens` WHERE parent = so.name) AS allergens_count,
			(SELECT COUNT(*) FROM `tabSales Order Addresses` WHERE parent = so.name) AS addresses_count,
			(SELECT COUNT(*) FROM `tabPayment Log` pl
				WHERE pl.document_type = 'Sales Order' AND pl.reference_doc = so.name) AS payment_logs,
			(SELECT COUNT(*) FROM `tabPayment Log` pl
				WHERE pl.document_type = 'Sales Order' AND pl.reference_doc = so.name
				AND pl.decision = 'ACCEPT') AS accepted_payments
		FROM `tabSales Order` so
		LEFT JOIN `tabCustomer` c ON c.name = so.customer
		WHERE so.is_online = 1
			AND DATE(so.creation) BETWEEN %(from_date)s AND %(to_date)s
		""".format(locked=locked),
		filters,
		as_dict=True,
	)


def user_key(order):
	if order.customer_user:
		return order.customer_user
	if order.customer and order.customer != ONLINE_CUSTOMER:
		return order.customer
	return order.owner


def order_level(order):
	"""The furthest screen this order shows the user reached."""
	paid = order.docstatus == 1 or (order.docstatus == 2 and cint(order.accepted_payments))
	if paid:
		return PAID_LEVEL
	if order.docstatus == 2:
		# Cancelled without a payment: treat as abandoned where its data stops.
		return get_last_step(order)[0]
	# Reaching the payment screen opens a gateway payment (locked_amount, since
	# Nov 2026) and usually leaves a Payment Log; before that, a fully filled draft.
	if flt(order.locked_amount) or cint(order.payment_logs):
		return PAYMENT_LEVEL
	return get_last_step(order)[0]


def user_levels(filters):
	"""{user: furthest level} over the app orders created in the range."""
	levels = {}
	for order in app_orders(filters):
		key = user_key(order)
		levels[key] = max(levels.get(key, 0), order_level(order))
	return levels


def reached(levels, level):
	return sum(1 for v in levels.values() if v >= level)


# --- Summary ------------------------------------------------------------------


def summary_view(filters, levels):
	signups = frappe.db.sql(
		"""
		SELECT name FROM `tabUser`
		WHERE user_type = 'Website User' AND name NOT IN ('Guest', 'Administrator')
			AND DATE(creation) BETWEEN %(from_date)s AND %(to_date)s
		""",
		filters,
		pluck=True,
	)
	ever_started = set(
		frappe.db.sql(
			"""
			SELECT DISTINCT COALESCE(c.user, so.owner)
			FROM `tabSales Order` so LEFT JOIN `tabCustomer` c ON c.name = so.customer
			WHERE so.is_online = 1
			""",
			pluck=True,
		)
	)
	never_started = sum(1 for u in signups if u not in ever_started)

	push_devices = frappe.db.sql(
		"""SELECT COUNT(DISTINCT user) FROM `tabFCM Token`
		WHERE DATE(creation) BETWEEN %(from_date)s AND %(to_date)s""",
		filters,
	)[0][0]

	payments = frappe.db.sql(
		"""
		SELECT COUNT(*) AS n, COUNT(DISTINCT reference_doc) AS orders,
			SUM(COALESCE(NULLIF(auth_amount, ''), req_amount, 0)) AS amount
		FROM `tabPayment Log`
		WHERE decision = 'ACCEPT' AND document_type = 'Sales Order'
			AND DATE(creation) BETWEEN %(from_date)s AND %(to_date)s
		""",
		filters,
		as_dict=True,
	)[0]

	paid_orders = frappe.db.sql(
		"""
		SELECT COUNT(*) AS n, SUM(COALESCE(NULLIF(rounded_total, 0), grand_total)) AS value,
			SUM(COALESCE(NULLIF(rounded_total, 0), grand_total) = 0) AS zero_value
		FROM `tabSales Order`
		WHERE docstatus = 1 AND IFNULL(dish_plan, '') != ''
			AND transaction_date BETWEEN %(from_date)s AND %(to_date)s
		""",
		filters,
		as_dict=True,
	)[0]

	started = len(levels)
	at_payment = reached(levels, PAYMENT_LEVEL)
	paid = reached(levels, PAID_LEVEL)

	def pct(n, d):
		return round(n / d * 100, 1) if d else 0

	data = [
		row("1", _("App installs"), None,
			_("Not recorded in the CRM. Take from App Store Connect and Google Play Console.")),
		row("1a", _("Users who allowed push notifications (proxy)"), push_devices,
			_("App users who registered a device for push in the range. Lower bound on active installs.")),
		row("2", _("Accounts created"), len(signups),
			_("App accounts (Website Users) created in the range.")),
		row("2a", _("...of which never opened the subscription builder"), never_started,
			_("Signed up but have no subscription order at all.")),
		row("3", _("Users who started a subscription"), started,
			_("Users with an app order created in the range: the builder creates one when opened.")),
		row("4", _("Users who reached the payment screen"), at_payment,
			_("{0}% of users who started.").format(pct(at_payment, started))),
		row("5", _("Users who completed payment"), paid,
			_("{0}% of users who started; {1}% of users who reached payment.").format(
				pct(paid, started), pct(paid, at_payment))),
		row("5a", _("Gateway payments accepted"), cint(payments.n),
			_("Accepted card payments ({0} orders), total QAR {1:,.2f}.").format(
				cint(payments.orders), flt(payments.amount))),
		row("5b", _("Subscriptions confirmed (all channels)"), cint(paid_orders.n),
			_("Submitted orders dated in the range, total QAR {0:,.2f}; {1} of them zero-value (vouchers or tests).").format(
				flt(paid_orders.value), cint(paid_orders.zero_value))),
	]

	columns = [
		{"fieldname": "no", "label": _("#"), "fieldtype": "Data", "width": 50},
		{"fieldname": "metric", "label": _("Metric"), "fieldtype": "Data", "width": 330},
		{"fieldname": "value", "label": _("Value"), "fieldtype": "Data", "width": 110},
		{"fieldname": "note", "label": _("How it is counted"), "fieldtype": "Data", "width": 560},
	]
	return columns, data


def row(no, metric, value, note):
	return {"no": no, "metric": metric, "value": _("n/a") if value is None else str(value), "note": note}


# --- Funnel ---------------------------------------------------------------------


def funnel_view(levels):
	started = len(levels)
	data = []
	prev = None
	for i, (level, screen) in enumerate(SCREENS):
		n = reached(levels, level)
		nxt = reached(levels, SCREENS[i + 1][0]) if i + 1 < len(SCREENS) else None
		data.append({
			"step": i + 1,
			"screen": screen,
			"users": n,
			"dropped": (n - nxt) if nxt is not None else None,
			"drop_rate": round((n - nxt) / n * 100, 1) if (nxt is not None and n) else None,
			"of_previous": round(n / prev * 100, 1) if prev else (100.0 if n else 0),
			"of_started": round(n / started * 100, 1) if started else 0,
		})
		prev = n

	columns = [
		{"fieldname": "step", "label": _("Step"), "fieldtype": "Int", "width": 60},
		{"fieldname": "screen", "label": _("Screen"), "fieldtype": "Data", "width": 230},
		{"fieldname": "users", "label": _("Users Reaching Screen"), "fieldtype": "Int", "width": 170},
		{"fieldname": "dropped", "label": _("Dropped on This Screen"), "fieldtype": "Int", "width": 170},
		{"fieldname": "drop_rate", "label": _("Drop Rate %"), "fieldtype": "Float", "precision": 1, "width": 110},
		{"fieldname": "of_previous", "label": _("% of Previous Screen"), "fieldtype": "Float", "precision": 1, "width": 150},
		{"fieldname": "of_started", "label": _("% of Started"), "fieldtype": "Float", "precision": 1, "width": 110},
	]

	worst = max((d for d in data if d["dropped"]), key=lambda d: d["dropped"], default=None)
	summary = [
		{"label": _("Users Started"), "value": started, "datatype": "Int", "indicator": "Blue"},
		{"label": _("Users Paid"), "value": data[-1]["users"], "datatype": "Int", "indicator": "Green"},
		{"label": _("Biggest Drop-off"), "value": worst["screen"] if worst else "-", "datatype": "Data", "indicator": "Red"},
	]
	chart = {
		"data": {"labels": [d["screen"] for d in data], "datasets": [{"name": _("Users"), "values": [d["users"] for d in data]}]},
		"type": "bar",
		"colors": ["#5e64ff"],
	}
	return columns, data, None, chart, summary


# --- Cancellations ----------------------------------------------------------------


def cancellations_view(filters):
	plans = subscription_report.get_plan_groups_map()
	rows = frappe.db.sql(
		"""
		SELECT name, customer, customer_name, transaction_date, dish_plan, period_type, period_count,
			subscription_status, docstatus, DATE(modified) AS cancelled_on, currency,
			COALESCE(NULLIF(rounded_total, 0), grand_total) AS value
		FROM `tabSales Order`
		WHERE IFNULL(dish_plan, '') != ''
			AND (docstatus = 2 OR (docstatus = 1 AND subscription_status = 'Cancelled'))
			AND DATE(modified) BETWEEN %(from_date)s AND %(to_date)s
		ORDER BY modified
		""",
		filters,
		as_dict=True,
	)

	include_zero = cint(filters.get("include_zero_value"))
	data, by_plan = [], {}
	for r in rows:
		if not include_zero and not flt(r.value):
			continue
		plan = plans.get(r.dish_plan)
		r.plan = plan.label if plan else r.dish_plan
		if filters.get("plan") and r.plan != filters.plan:
			continue
		by_plan[r.plan] = by_plan.get(r.plan, 0) + 1
		data.append({
			"cancelled_on": r.cancelled_on,
			"order": r.name,
			"order_date": r.transaction_date,
			"customer": r.customer,
			"customer_name": r.customer_name,
			"plan": r.plan,
			"duration": subscription_report.duration_label(r),
			"type": _("Subscription cancelled") if r.docstatus == 1 else _("Order document cancelled"),
			"value": flt(r.value),
			"currency": r.currency,
		})

	columns = [
		{"fieldname": "cancelled_on", "label": _("Cancelled On"), "fieldtype": "Date", "width": 110},
		{"fieldname": "order", "label": _("Order"), "fieldtype": "Link", "options": "Sales Order", "width": 160},
		{"fieldname": "order_date", "label": _("Order Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "customer", "label": _("Customer"), "fieldtype": "Link", "options": "Customer", "width": 140},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data", "width": 160},
		{"fieldname": "plan", "label": _("Plan"), "fieldtype": "Data", "width": 120},
		{"fieldname": "duration", "label": _("Duration"), "fieldtype": "Data", "width": 90},
		{"fieldname": "type", "label": _("Type"), "fieldtype": "Data", "width": 180},
		{"fieldname": "value", "label": _("Order Value"), "fieldtype": "Currency", "options": "currency", "width": 120},
		{"fieldname": "currency", "label": _("Currency"), "fieldtype": "Link", "options": "Currency", "hidden": 1},
	]
	summary = [{"label": _("Cancellations"), "value": len(data), "datatype": "Int", "indicator": "Red"}] + [
		{"label": plan, "value": n, "datatype": "Int", "indicator": "Orange"}
		for plan, n in sorted(by_plan.items(), key=lambda x: -x[1])
	]
	chart = None
	if by_plan:
		chart = {
			"data": {"labels": list(by_plan), "datasets": [{"name": _("Cancellations"), "values": list(by_plan.values())}]},
			"type": "bar",
			"colors": ["#ff5858"],
		}
	return columns, data, None, chart, summary
