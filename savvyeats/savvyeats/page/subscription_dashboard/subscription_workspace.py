"""Subscription Dashboard workspace: finish and manage a subscription for a customer.

The wizard in subscription_dashboard.py opens a draft. This module takes it the rest
of the way the mobile app does — dishes, customer profile, voucher and review,
payment — and manages it once paid: pause, resume, renew and dish swaps.

Every step runs the app's own API (savvyeats.api.*), so the rules are the app's and
cannot drift. Those functions only accept the order's owner, and staff are not the
owner, so they run inside _as_owner. Rules the app enforces on the phone rather than
on the server (dish counts, the first-week check, pause limits, renewal window, the
dish-swap cut-off) are repeated here, with the Flutter source they come from named.

MY WAY plans are out of scope for now: their builder is a separate project.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, flt, get_url, getdate, today

from savvyeats.api.utils import MY_WAY_UI_TYPE
from savvyeats.custom.sales_order_savvyeats import validate_addresses
from savvyeats.custom.subscription_rules import local_phone
from savvyeats.savvyeats.page.subscription_dashboard.subscription_dashboard import _check_access

ITEM_NOT_SELECTED = "Item Not Selected"
GENDERS = ("Male", "Female")
# ReplaceItemsCubit / MealQuantityPolicy.perDishMaxQuantity
MAX_DISH_QTY = 100
# PauseSubscriptionPage._maxPauseAfterSubscriptionEnd
MAX_PAUSE_AFTER_END_DAYS = 90
# renewal_eligibility.dart defaultRenewalWindowDays
DEFAULT_RENEWAL_WINDOW_DAYS = 7
CASH = "Cash"


# --- running the app's API on the customer's behalf ----------------------------


@contextmanager
def _as_user(user):
	"""Run as `user`, then put the staff member's session back exactly as it was.

	frappe.set_user alone is not enough: it also blanks the session's sid and data
	(the CSRF token lives there) and the request's form_dict, which would break the
	staff member's next request.
	"""
	session = frappe.local.session
	original = (session.user, session.sid, session.data, frappe.local.form_dict)
	frappe.set_user(user)
	try:
		yield
	finally:
		frappe.set_user(original[0])
		session.sid, session.data, frappe.local.form_dict = original[1], original[2], original[3]


def _as_owner(order):
	return _as_user(frappe.db.get_value("Sales Order", order, "owner"))


def _app_call(order, fn, *args, **kwargs):
	"""Call an app API function as the order's owner; raise its error message."""
	with _as_owner(order):
		result = fn(*args, **kwargs)
	if isinstance(result, dict) and result.get("status") == "error":
		frappe.throw(result.get("message_en") or _("The request was refused."))
	return result.get("data") if isinstance(result, dict) else result


def _order(name):
	_check_access()
	if not frappe.db.exists("Sales Order", name):
		frappe.throw(_("Subscription {0} not found.").format(name))
	return frappe.get_doc("Sales Order", name)


def _is_my_way(order):
	return bool(order.dish_plan) and frappe.db.get_value("Dish Plan", order.dish_plan, "ui_type") == MY_WAY_UI_TYPE


def _buffer_days():
	return max(cint(frappe.db.get_single_value("App Settings", "buffer_days")), 0)


# --- the order as the workspace shows it ---------------------------------------


@frappe.whitelist()
def get_order(order):
	doc = _order(order)
	data = {
		"name": doc.name,
		"docstatus": doc.docstatus,
		"subscription_status": doc.subscription_status,
		"customer": doc.customer,
		"customer_name": doc.customer_name,
		"owner_is_customer": doc.owner == frappe.db.get_value("Customer", doc.customer, "user"),
		"dish_plan": doc.dish_plan,
		"my_way": _is_my_way(doc),
		"meal_choice": doc.meal_choice,
		"meals": [m.meal for m in doc.meals],
		"week_plan": doc.week_plan,
		"period_type": doc.period_type,
		"period_count": doc.period_count,
		"start_date": doc.start_date,
		"actual_start_date": doc.actual_start_date,
		"actual_end_date": doc.actual_end_date,
		"end_date": doc.end_date,
		"delivery_time_slot": doc.delivery_time_slot,
		"delivery_dates": [
			{"date": d.delivery_date, "day": d.day, "status": d.status, "address": d.address} for d in doc.delivery_dates
		],
		"addresses": [
			{"name": a.address, "title": frappe.db.get_value("Address", a.address, "address_title") or a.address}
			for a in doc.addresses
		],
		"allergens": [a.allergen for a in doc.allergens],
		"coupon_code": doc.coupon_code,
		"currency": doc.currency,
		"totals": {
			"total": flt(doc.total),
			"total_taxes_and_charges": flt(doc.total_taxes_and_charges),
			"additional_discount_percentage": flt(doc.additional_discount_percentage),
			"discount_amount": flt(doc.discount_amount),
			"grand_total": flt(doc.grand_total),
			"rounded_total": flt(doc.rounded_total) or flt(doc.grand_total),
		},
		"items": [
			{
				"name": i.name,
				"item_code": i.item_code,
				"item_name": i.item_name,
				"meal": i.meal or "",
				"delivery_date": i.delivery_date,
				"qty": flt(i.qty),
				"rate": flt(i.rate),
				"amount": flt(i.amount),
				"note": i.get("note") or "",
				"is_extra": cint(i.get("is_extra")),
				"extra_portion": cint(i.get("extra_portion")),
			}
			for i in doc.items
		],
		"profile": _profile(doc),
		"pause_count": cint(doc.pause_count),
		"pause_start_date": doc.pause_start_date,
		"pause_end_date": doc.pause_end_date,
		"renewal_of": doc.get("renewal_of"),
		"buffer_days": _buffer_days(),
	}
	if doc.docstatus == 0:
		data["payment_blockers"] = _payment_blockers(doc)
		data["payment_link"] = get_url("/skip-cash/{0}".format(doc.name))
		data["payment_logged"] = bool(
			frappe.db.exists("Payment Log", {"document_type": "Sales Order", "reference_doc": doc.name, "decision": "ACCEPT"})
		)
	else:
		data["payments"] = frappe.db.sql(
			"""
			SELECT pe.name, pe.posting_date, pe.mode_of_payment, per.allocated_amount AS amount
			FROM `tabPayment Entry Reference` per
			JOIN `tabPayment Entry` pe ON pe.name = per.parent
			WHERE per.reference_doctype = 'Sales Order' AND per.reference_name = %s AND pe.docstatus = 1
			ORDER BY pe.posting_date
			""",
			doc.name,
			as_dict=True,
		)
		data["manage"] = _manage_state(doc)
	return data


@frappe.whitelist()
def get_customer_subscriptions(customer):
	_check_access()
	frappe.has_permission("Customer", "read", customer, throw=True)
	rows = frappe.get_all(
		"Sales Order",
		filters={"customer": customer, "docstatus": ["<", 2]},
		fields=[
			"name", "docstatus", "subscription_status", "dish_plan", "period_type", "period_count",
			"actual_start_date", "actual_end_date", "rounded_total", "grand_total", "currency",
			"is_online", "expired", "renewal_of", "transaction_date",
		],
		order_by="creation desc",
	)
	# Drafts the app no longer offers (expired, or not an app draft) are noise here.
	return [r for r in rows if r.docstatus == 1 or (r.is_online and not r.expired)]


# --- 1. dishes -----------------------------------------------------------------


def _meal_limits(order):
	"""min/max dishes per meal and day, derived as the app's Meal model does
	(meal.dart: min = min_qty, else 1 when mandatory; max = max_qty, at least min,
	else min, or no limit when min is 0)."""
	plan = frappe.get_cached_doc("Dish Plan", order.dish_plan)
	limits = {}
	for m in plan.meals:
		lo = max(cint(m.min_qty) if m.min_qty is not None else (1 if m.mandatory else 0), 0)
		hi = cint(m.max_qty)
		hi = (None if lo == 0 else lo) if hi <= 0 else max(hi, lo)
		limits[m.meal] = {"min": lo, "max": hi}
	return limits


def _first_week_end(order):
	"""The app insists only on the first 7 days from the start date
	(pick_dishes_validation_helper.dart); later days may stay unpicked."""
	return add_days(getdate(order.start_date), 7)


@frappe.whitelist()
def get_dish_options(order):
	doc = _order(order)
	if doc.docstatus != 0 and not doc.dish_plan:
		frappe.throw(_("This subscription has no plan."))
	if _is_my_way(doc):
		frappe.throw(_("MY WAY plans cannot be edited from the Subscription Dashboard yet."))
	plan = _app_call(doc.name, _api("items", "get_plan_items"), doc.name) or {}

	dates = {}
	for day, meals in (plan.get("dates") or {}).items():
		dates[day] = {
			meal: [
				{
					"item_code": x["item_code"],
					"item_name": (x.get("item_name") or x["item_code"]),
					"default": cint(x.get("default")),
					"image": (x.get("doc") or {}).get("image"),
				}
				for x in items or []
				if x.get("item_code") and x["item_code"] != ITEM_NOT_SELECTED
			]
			for meal, items in (meals or {}).items()
		}
	addons = [
		{"item_code": a.get("name"), "item_name": (a.get("doc") or {}).get("item_name") or a.get("name"), "rate": flt(a.get("rate"))}
		for a in plan.get("addons") or []
	]
	return {
		"dates": dates,
		"addons": addons,
		"limits": _meal_limits(doc),
		"first_week_end": _first_week_end(doc),
		"edit_from": add_days(getdate(today()), 1 + _buffer_days()),
	}


def _dish_errors(doc, rows, options):
	"""Check a dish selection the way the app's pick-dishes step does. Returns
	(blocking errors, dates to leave for the customer)."""
	limits = _meal_limits(doc)
	meals = [m.meal for m in doc.meals]
	delivery_dates = sorted({str(getdate(d.delivery_date)) for d in doc.delivery_dates})
	first_week_end = _first_week_end(doc)
	addon_codes = {a["item_code"] for a in options["addons"]}

	errors, incomplete = [], set()
	counts = {}
	for r in rows:
		day = str(getdate(r["delivery_date"]))
		if day not in delivery_dates:
			errors.append(_("{0} is not a delivery date of this subscription.").format(day))
			continue
		if not 1 <= cint(r.get("qty") or 1) <= MAX_DISH_QTY:
			errors.append(_("Quantity must be between 1 and {0}.").format(MAX_DISH_QTY))
		meal = r.get("meal") or ""
		if not meal:
			if r["item_code"] not in addon_codes:
				errors.append(_("{0} is not an add-on.").format(r["item_code"]))
			continue
		if meal not in meals:
			errors.append(_("{0} is not a meal of this subscription.").format(meal))
			continue
		offered = {x["item_code"] for x in options["dates"].get(day, {}).get(meal, [])}
		if r["item_code"] not in offered:
			errors.append(_("{0} is not on the {1} menu for {2}.").format(r["item_code"], meal, day))
		if not cint(r.get("is_extra")):
			counts[(day, meal)] = counts.get((day, meal), 0) + 1

	for day in delivery_dates:
		for meal in meals:
			lim = limits.get(meal, {"min": 0, "max": None})
			n = counts.get((day, meal), 0)
			if lim["max"] is not None and n > lim["max"]:
				# Extras must be added as extras: the app refuses a base dish over the max.
				errors.append(_("{0}: {1} allows up to {2}. Selected {3}.").format(day, meal, lim["max"], n))
			elif n < lim["min"]:
				if getdate(day) < first_week_end:
					errors.append(_("{0}: {1} requires at least {2}. Selected {3}.").format(day, meal, lim["min"], n))
				else:
					incomplete.add(day)
	return errors, sorted(incomplete)


@frappe.whitelist(methods=["POST"])
def save_dishes(order, items):
	"""Save a draft's dish selection through the app's add_items."""
	doc = _order(order)
	if doc.docstatus != 0:
		frappe.throw(_("Dishes of a paid subscription are changed one by one; use Change dishes."))
	if _is_my_way(doc):
		frappe.throw(_("MY WAY plans cannot be edited from the Subscription Dashboard yet."))
	rows = frappe.parse_json(items) or []
	options = get_dish_options(order)
	errors, incomplete = _dish_errors(doc, rows, options)
	if errors:
		frappe.throw("<br>".join(map(frappe.utils.escape_html, errors)), title=_("Dishes not saved"))

	# As the app does, a later day left incomplete is dropped whole and filled with
	# "Item Not Selected" by add_items, for the customer to pick later.
	keep = [r for r in rows if str(getdate(r["delivery_date"])) not in incomplete]
	# add_items flags rows past the meal's max as extras in the order it receives them.
	keep.sort(key=lambda r: cint(r.get("is_extra")))
	payload = [
		{
			"item_code": r["item_code"],
			"meal": r.get("meal") or "",
			"delivery_date": str(getdate(r["delivery_date"])),
			"qty": max(cint(r.get("qty") or 1), 1),
			"note": (r.get("note") or "").strip(),
			"extra_portion": cint(r.get("extra_portion")),
		}
		for r in keep
	]
	_app_call(doc.name, _api("order", "add_items"), doc.name, payload)
	# The app moves the draft on to checkout once dishes are saved.
	frappe.db.set_value("Sales Order", doc.name, "order_state", "checkout", update_modified=False)
	return {"left_for_customer": incomplete}


@frappe.whitelist(methods=["POST"])
def set_meal_choice(order, meal_choice):
	"""The app's Meal Setup step, asked afresh on every order and renewal: the
	customer picks dishes, or Savvy's team curates them. For Savvy Choice the app
	saves no dishes (add_items with none), so every meal is "Item Not Selected"."""
	doc = _order(order)
	if doc.docstatus != 0:
		frappe.throw(_("This subscription is already paid."))
	if meal_choice not in ("User Select Meal", "Savvy Choice"):
		frappe.throw(_("Select a valid Meal Choice."))
	frappe.db.set_value("Sales Order", doc.name, "meal_choice", meal_choice)
	if meal_choice == "Savvy Choice":
		_app_call(doc.name, _api("order", "add_items"), doc.name, [])
		frappe.db.set_value("Sales Order", doc.name, "order_state", "checkout", update_modified=False)
	return get_order(order)


@frappe.whitelist(methods=["POST"])
def replace_dishes(order, changes):
	"""Swap dishes on a paid subscription, as the app's Edit Items does
	(replace_items_cubit.dart): same date and meal, not inside the buffer window,
	only the dish changes."""
	doc = _order(order)
	if doc.docstatus != 1:
		frappe.throw(_("This subscription is not paid yet; use Dishes."))
	if _is_my_way(doc):
		frappe.throw(_("Editing a MY WAY plan is not available yet."))
	changes = frappe.parse_json(changes) or []
	if not changes:
		frappe.throw(_("No changes to save."))
	options = get_dish_options(order)
	edit_from = getdate(options["edit_from"])
	rows = {i.name: i for i in doc.items}
	addon_codes = {a["item_code"] for a in options["addons"]}
	payload = []
	for c in changes:
		row = rows.get(c.get("name"))
		if not row:
			frappe.throw(_("Row {0} is not part of this subscription.").format(c.get("name")))
		if getdate(row.delivery_date) < edit_from:
			frappe.throw(_("Changes within the buffer window can't be edited ({0}).").format(row.delivery_date))
		day = str(getdate(row.delivery_date))
		offered = addon_codes if not row.meal else {x["item_code"] for x in options["dates"].get(day, {}).get(row.meal, [])}
		if c.get("item_code") not in offered:
			frappe.throw(_("{0} is not on the menu for {1}.").format(c.get("item_code"), day))
		if c["item_code"] != row.item_code:
			payload.append({"name": row.name, "item_code": c["item_code"]})
	if not payload:
		frappe.throw(_("No changes to save."))
	_app_call(doc.name, _api("order", "update_items"), doc.name, payload)
	return {"changed": len(payload)}


# --- 2. customer profile -------------------------------------------------------


def _profile(doc):
	"""The app's checkout contact step, read from the customer's app user when they
	have one, else from the Customer (where the dashboard keeps it until signup)."""
	cust = frappe.db.get_value(
		"Customer", doc.customer,
		["customer_name", "mobile_no", "gender", "user", "birth_date", "hear_about_us", "referred_by"],
		as_dict=True,
	) or frappe._dict()
	user = frappe._dict()
	if cust.user:
		user = frappe.db.get_value(
			"User", cust.user, ["first_name", "gender", "phone", "mobile_no", "birth_date", "hear_about_us", "referred_by"],
			as_dict=True,
		) or frappe._dict()
	profile = {
		"full_name": doc.get("contact_person_name") or user.first_name or cust.customer_name,
		"gender": user.gender or cust.gender,
		"birth_date": user.birth_date or cust.birth_date,
		"phone": local_phone(doc.get("contact_phone") or user.phone or user.mobile_no or cust.mobile_no),
		"hear_about_us": user.hear_about_us or cust.hear_about_us,
		"referred_by": user.referred_by or cust.referred_by,
	}
	profile["missing"] = _profile_errors(profile)
	return profile


def _profile_errors(p):
	"""contact_info_step_widget.dart: all required but Referred by."""
	errors = []
	if not (p.get("full_name") or "").strip():
		errors.append(_("Full name is required."))
	if p.get("gender") not in GENDERS:
		errors.append(_("Gender is required."))
	if not p.get("birth_date"):
		errors.append(_("Date of birth is required."))
	elif getdate(p["birth_date"]) > getdate(today()):
		errors.append(_("Date of birth cannot be in the future."))
	if len(local_phone(p.get("phone"))) != 8:
		errors.append(_("Phone must be 8 digits."))
	if not (p.get("hear_about_us") or "").strip():
		errors.append(_("How did you hear about us is required."))
	return errors


@frappe.whitelist(methods=["POST"])
def save_profile(order, data):
	doc = _order(order)
	p = frappe._dict(frappe.parse_json(data) or {})
	p.full_name = (p.full_name or "").strip()
	p.hear_about_us = (p.hear_about_us or "").strip()
	p.referred_by = (p.referred_by or "").strip()
	p.phone = local_phone(p.phone)
	errors = _profile_errors(p)
	if errors:
		frappe.throw("<br>".join(errors), title=_("Profile not saved"))

	values = {
		"gender": p.gender,
		"birth_date": getdate(p.birth_date),
		"hear_about_us": p.hear_about_us,
		"referred_by": p.referred_by,
	}
	frappe.db.set_value("Customer", doc.customer, values)
	user = frappe.db.get_value("Customer", doc.customer, "user")
	if user:
		# Same fields the app's update_contact_information writes on the User.
		frappe.db.set_value("User", user, dict(values, first_name=p.full_name, phone=p.phone))
	if doc.docstatus == 0:
		frappe.db.set_value("Sales Order", doc.name, {"contact_person_name": p.full_name, "contact_phone": p.phone})
	return _profile(frappe.get_doc("Sales Order", doc.name))


# --- 3. voucher ----------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def apply_voucher(order, voucher_code):
	doc = _order(order)
	code = (voucher_code or "").strip()
	if not code:
		frappe.throw(_("Enter Voucher Code"))
	_app_call(doc.name, _api("order", "apply_voucher_code"), doc.name, code)
	return get_order(order)


@frappe.whitelist(methods=["POST"])
def remove_voucher(order):
	"""The app has no way to take a voucher off; staff need one when a code was
	applied by mistake. Clears the code and the discount it set."""
	doc = _order(order)
	if doc.docstatus != 0:
		frappe.throw(_("This subscription is already paid."))
	doc.coupon_code = ""
	doc.additional_discount_percentage = 0
	doc.discount_amount = 0
	doc.flags.ignore_permissions = True
	doc.flags.ignore_addresses = True
	doc.flags.rates_set_by_api = True
	doc.save()
	return get_order(order)


# --- 4. payment ----------------------------------------------------------------


def _payment_blockers(doc):
	"""What must be in place before the customer pays, as the app's checkout needs."""
	blockers = []
	if not doc.dish_plan:
		return [_("Choose a plan first (start over with the plan step).")]
	if _is_my_way(doc):
		blockers.append(_("MY WAY plans cannot be paid from the Subscription Dashboard yet."))
	if doc.expired:
		blockers.append(_("This draft has expired. Create it again with a later start date."))
	elif doc.actual_start_date and getdate(doc.actual_start_date) < add_days(getdate(today()), _buffer_days()):
		blockers.append(_("The first delivery is inside the kitchen buffer. Create the draft again with a later start date."))
	if doc.meal_choice != "Savvy Choice":
		first_week_end = _first_week_end(doc)
		if any(i.item_code == ITEM_NOT_SELECTED and getdate(i.delivery_date) < first_week_end for i in doc.items):
			blockers.append(_("Pick the dishes for the first week."))
	if not doc.items:
		blockers.append(_("The plan has no meals priced yet."))
	result = validate_addresses(doc, throw=False)
	if isinstance(result, dict) and result.get("status") == "error":
		blockers.append(result.get("message_en"))
	missing = _profile(doc)["missing"]
	if missing:
		blockers.append(_("Complete the customer profile: {0}").format(" ".join(missing)))
	return blockers


@frappe.whitelist(methods=["POST"])
def check_link_payment(order):
	"""After the customer pays by link: confirm the order now instead of waiting for
	the five-minute job, through the app's verify_payment."""
	doc = _order(order)
	if doc.docstatus == 1:
		return {"paid": True}
	if not frappe.db.exists("Payment Log", {"document_type": "Sales Order", "reference_doc": doc.name, "decision": "ACCEPT"}):
		return {"paid": False}
	_app_call(doc.name, _api("payment", "verify_payment"), doc.name)
	return {"paid": True}


@frappe.whitelist(methods=["POST"])
def record_cash_payment(order, terms_accepted=0):
	"""Staff took the payment in cash: confirm the order and book the payment."""
	doc = _order(order)
	frappe.has_permission("Payment Entry", "create", throw=True)
	if doc.docstatus != 0:
		frappe.throw(_("This subscription is already paid."))
	if not cint(terms_accepted):
		# The app's review step will not pay until the terms are accepted.
		frappe.throw(_("The customer must accept the Privacy Policy and Terms of Use."))
	blockers = _payment_blockers(doc)
	if blockers:
		frappe.throw("<br>".join(map(frappe.utils.escape_html, blockers)), title=_("Not ready for payment"))
	if not frappe.db.get_value("Mode of Payment", CASH, "enabled"):
		frappe.throw(_("Mode of Payment {0} is not enabled.").format(CASH))

	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	from savvyeats.api.payment import increment_users_subscribed_if_new_customer

	staff = frappe.session.user
	doc = validate_addresses(doc)
	doc.flags.ignore_permissions = True
	# before_submit decides Active vs Pending, as for an app payment.
	doc.submit()
	if flt(doc.rounded_total or doc.grand_total) > 0:
		with _as_user("Administrator"):
			pe = get_payment_entry(doc.doctype, doc.name)
			pe.update({
				"mode_of_payment": CASH,
				"reference_no": doc.name,
				"reference_date": getdate(),
				"remarks": "Cash payment against {0} {1}, recorded on the Subscription Dashboard by {2}".format(
					doc.doctype, doc.name, staff
				),
			})
			pe.set_missing_values()
			pe.flags.ignore_permissions = True
			pe.insert()
			pe.submit()
	increment_users_subscribed_if_new_customer(doc.customer)
	return get_order(order)


# --- 5. managing a paid subscription -------------------------------------------


def _manage_state(doc):
	settings = frappe.get_cached_doc("App Settings")
	max_pause = cint(settings.max_pause_count) or 1
	remaining = max(max_pause - cint(doc.pause_count), 0)
	end = getdate(doc.end_date) if doc.end_date else None
	today_date = getdate(today())

	upcoming = frappe.db.get_value(
		"Sales Order", {"renewal_of": doc.name, "docstatus": 1, "subscription_status": "Pending"}, "name"
	)
	draft_renewal = frappe.db.get_value("Sales Order", {"renewal_of": doc.name, "docstatus": 0}, "name")
	window = cint(settings.renewal_window_days) or DEFAULT_RENEWAL_WINDOW_DAYS
	days_left = date_diff(doc.actual_end_date, today_date) if doc.actual_end_date else None

	renew_blockers = []
	if not cint(settings.enable_pre_renewal):
		renew_blockers.append(_("Pre-renewal is turned off in App Settings."))
	if doc.subscription_status != "Active":
		renew_blockers.append(_("Only an active subscription can be renewed."))
	if upcoming:
		renew_blockers.append(_("A renewal is already scheduled: {0}.").format(upcoming))
	if days_left is not None and days_left > window:
		renew_blockers.append(_("Renewal opens {0} days before the end ({1} days left).").format(window, days_left))

	return {
		"pause_enabled": bool(cint(settings.enable_pause_subscription_feature)),
		"max_pause": max_pause,
		"pauses_left": remaining,
		"pause_from": today_date,
		"pause_until": end if end and end >= today_date else add_days(today_date, 365),
		"pause_end_until": add_days(end or today_date, MAX_PAUSE_AFTER_END_DAYS),
		"renew_blockers": renew_blockers,
		"upcoming_renewal": upcoming,
		"draft_renewal": draft_renewal,
		"my_way": _is_my_way(doc),
	}


@frappe.whitelist(methods=["POST"])
def pause(order, start_date, end_date):
	"""pause_subscription with the limits the app's pause page applies
	(pause_subscription_cubit.dart)."""
	doc = _order(order)
	state = _manage_state(doc)
	if not state["pause_enabled"]:
		frappe.throw(_("Pause subscription feature is currently disabled."))
	if doc.subscription_status != "Active":
		frappe.throw(_("Only an active subscription can be paused."))
	if not state["pauses_left"]:
		frappe.throw(_("This subscription has already used its {0} pause(s).").format(state["max_pause"]))
	if not start_date:
		frappe.throw(_("Start date is required."))
	if not end_date:
		frappe.throw(_("End date is required."))
	start, end = getdate(start_date), getdate(end_date)
	if end <= start:
		frappe.throw(_("End date must be after start date."))
	if start < getdate(state["pause_from"]):
		frappe.throw(_("Start date cannot be in the past."))
	if start > getdate(state["pause_until"]):
		frappe.throw(_("Start date cannot be after the subscription end date."))
	if end > getdate(state["pause_end_until"]):
		frappe.throw(_("End date cannot be more than {0} days after the subscription end date.").format(MAX_PAUSE_AFTER_END_DAYS))
	_app_call(doc.name, _api("subscription", "pause_subscription"), doc.name, str(start), str(end))
	return get_order(order)


@frappe.whitelist(methods=["POST"])
def resume(order):
	doc = _order(order)
	_app_call(doc.name, _api("subscription", "resume_subscription"), doc.name)
	return get_order(order)


@frappe.whitelist(methods=["POST"])
def renew(order):
	"""create_renewal, when the app would show Renew Now (renewal_eligibility.dart).
	The renewal is a draft the workspace then finishes like any other."""
	doc = _order(order)
	state = _manage_state(doc)
	if state["renew_blockers"]:
		frappe.throw("<br>".join(state["renew_blockers"]), title=_("Cannot renew"))
	data = _app_call(doc.name, _api("subscription", "create_renewal"), doc.name)
	# So that the customer gets it on signup if they have no app account yet, and the
	# app's rules guard it like any other dashboard draft.
	frappe.db.set_value("Sales Order", data["name"], "created_from_dashboard", 1, update_modified=False)
	return {"name": data["name"], "has_gap": data.get("has_gap"), "gap_days": data.get("gap_days"), "start_date": data.get("start_date")}


def _api(module, name):
	return frappe.get_attr("savvyeats.api.{0}.{1}".format(module, name))
