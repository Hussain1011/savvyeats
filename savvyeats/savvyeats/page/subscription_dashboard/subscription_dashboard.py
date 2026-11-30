"""Subscription Dashboard: staff create a subscription on a customer's behalf.

Staff create or pick a Customer and open a draft subscription for them — the
same draft the app's get_draft_order starts from — with as much of it filled in
as they know: plan (priced), delivery addresses and preferences (allergens,
health goals, delivery contact), all optional. When that person signs up or logs
in to the app with the same mobile number, link_customer_by_mobile (wired through
hooks, not the app's API) attaches the Customer to their User and the draft shows
up in the app, where they finish it, pick dishes and pay. See
create_draft_subscription.

The dashboard never takes payment, so everything it creates is an app draft
(is_online): a desk-only order would have no way to be paid.

Everything the dashboard needs lives in this module; the mobile app's API
(savvyeats.api.*) is only imported from, never changed.

Meals are not picked here: every delivery date gets the same "Item Not Selected"
rows the app's add_items produces when nothing is chosen, so the order is priced
exactly as it would be from the app and dishes are picked later.

MY WAY plans are excluded: they are priced per component, so an order with no
components selected would come out at zero.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from savvyeats.api.order import _add_dish_plan_items
from savvyeats.api.utils import MY_WAY_UI_TYPE
from savvyeats.custom.sales_order_savvyeats import sales_order_delivery

# Qatar only for now; customers are stored as +974XXXXXXXX.
COUNTRY_CODE = "974"
WEEK_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# The rules below mirror the mobile app's plan builder and checkout, so a draft made
# here is one the customer could have made themselves.
# App fallbacks when App Settings leaves the period limits empty (SelectPhaseCubit).
DEFAULT_MAX_WEEKS = 52
DEFAULT_MAX_MONTHS = 24
# A week plan must deliver at least this many days (SelectDeliveryDaysCubit).
MIN_WEEK_PLAN_DAYS = 5
# Without a plan end date, the latest start is this many days after the earliest.
START_WINDOW_DAYS = 365
MEAL_CHOICES = ("User Select Meal", "Savvy Choice")


def _check_access():
	# Every endpoint here is staff-only. Being whitelisted, they are otherwise callable
	# by any logged-in user — app customers included.
	frappe.has_permission("Sales Order", "create", throw=True)


@frappe.whitelist()
def get_setup_data():
	_check_access()
	settings = frappe.get_cached_doc("App Settings")
	today_date = getdate(today())

	dish_plans = []
	for name in frappe.get_all(
		"Dish Plan",
		filters={"enabled": 1, "ui_type": ["!=", MY_WAY_UI_TYPE]},
		order_by="sorting_order asc",
		pluck="name",
	):
		plan = frappe.get_cached_doc("Dish Plan", name)
		if plan.has_date_limit and plan.end_date and getdate(plan.end_date) < today_date:
			continue

		week_plans = []
		for wp in plan.week_plans:
			days = [d.day for d in frappe.get_cached_doc("Week Plan", wp.week_plan).days]
			week_plans.append({"name": wp.week_plan, "days": days})

		earliest, latest = _start_window(plan)
		dish_plans.append({
			"name": plan.name,
			"earliest_start": earliest,
			"latest_start": latest,
			"label": plan.display_plan_name or plan.plan_name,
			"ui_type": plan.ui_type,
			"has_date_limit": cint(plan.has_date_limit),
			"start_date": plan.start_date,
			"end_date": plan.end_date,
			"min_calories": cint(plan.min_calories),
			"max_calories": cint(plan.max_calories),
			"meals": [
				{"meal": m.meal, "mandatory": cint(m.mandatory), "min_qty": cint(m.min_qty), "max_qty": cint(m.max_qty)}
				for m in plan.meals
			],
			"week_plans": week_plans,
		})

	return {
		"dish_plans": dish_plans,
		"delivery_time_slots": frappe.get_all(
			"Delivery Time Slot",
			filters={"enabled": 1},
			fields=["name", "from_time", "to_time"],
			order_by="sorting_order asc",
		),
		"allergens": frappe.get_all("Allergen", filters={"enabled": 1}, order_by="allergen asc", pluck="name"),
		"health_goals": frappe.get_all("Health Goal", filters={"enabled": 1}, order_by="health_goal asc", pluck="name"),
		"max_weeks": _period_limit("Week"),
		"max_months": _period_limit("Month"),
		"buffer_days": cint(settings.buffer_days),
		"week_days": WEEK_DAYS,
	}


@frappe.whitelist()
def get_customer_details(customer):
	_check_access()
	frappe.has_permission("Customer", "read", customer, throw=True)
	cust = frappe.db.get_value(
		"Customer", customer, ["name", "customer_name", "mobile_no", "email_id", "gender", "user"], as_dict=True
	)
	if not cust:
		frappe.throw(_("Customer {0} not found").format(customer))

	cust.addresses = [_address_summary(name) for name in _customer_address_names(cust)]
	cust.draft_order = _open_draft(cust.name)
	return cust


@frappe.whitelist(methods=["POST"])
def create_draft_subscription(data):
	"""Phase 1: a Customer plus an empty draft subscription for the app to pick up.

	The draft has exactly the shape get_draft_order creates (is_online, not expired,
	no plan), so the app resumes it as the customer's checkout. A customer keeps a
	single open draft — get_draft_order only ever reads one — so an existing one is
	returned instead of creating another.

	Delivery addresses are optional. Picked or added ones go on the draft (replacing
	those of a reused draft); the app can still change them. Only a weekday set on
	two addresses is caught here — day coverage is checked by the app at checkout.

	The plan is optional too. When one is given the draft is planned and priced the
	way the app's add_items would leave it (every meal "Item Not Selected"), replacing
	the plan of a reused draft; the customer picks dishes and pays in the app.

	Preferences are optional as well. Allergens, health goals and the delivery
	contact replace a reused draft's only when given, so leaving them empty keeps
	what the customer already set in the app.
	"""
	_check_access()
	data = frappe._dict(frappe.parse_json(data))
	prefs = _preferences(data)

	has_plan = bool(data.get("dish_plan"))
	if has_plan:
		errors = _plan_errors(data)
		if errors:
			frappe.throw("<br>".join(errors), title=_("Cannot create draft"))

	has_addresses = bool(data.get("addresses") or data.get("new_addresses"))
	if has_addresses:
		issues = [frappe.utils.escape_html(e) for e in _new_address_errors(data.get("new_addresses"))]
		# With a plan, the addresses must cover every delivery day, as at the app's
		# checkout; without one only a day set on two addresses can be caught.
		needed = _week_plan_days(data.get("week_plan")) if has_plan else set()
		issues += map(frappe.utils.escape_html, _address_coverage(data, needed)["address_issues"])
		if issues:
			frappe.throw("<br>".join(issues), title=_("Cannot create draft"))

	customer = _get_or_create_customer(data)
	cust = frappe.db.get_value("Customer", customer, ["customer_name", "mobile_no", "user"], as_dict=True)
	if not cust.user and mobile_error(normalize_mobile(cust.mobile_no)):
		frappe.throw(
			_("Customer {0} needs a valid Qatar mobile no, so the draft can reach their app.").format(customer)
		)

	addresses = _resolve_addresses(data, customer, cust.customer_name, cust.mobile_no) if has_addresses else []

	name = _open_draft(customer)
	reused = bool(name)
	if reused:
		order = frappe.get_doc("Sales Order", name) if addresses or has_plan or prefs else None
	else:
		order = frappe.get_doc({
			"doctype": "Sales Order",
			"customer": customer,
			"customer_name": cust.customer_name,
			"title": cust.customer_name,
			"is_online": 1,
			"expired": 0,
			"transaction_date": today(),
		})
	if order:
		if addresses:
			order.set("addresses", [{"address": address} for address in addresses])
			order.customer_address = addresses[0]
		if prefs.allergens:
			order.set("allergens", [{"allergen": a} for a in prefs.allergens])
		if prefs.health_goals:
			order.set("health_goals", [{"health_goal": h} for h in prefs.health_goals])
		if prefs.contact_person_name:
			order.contact_person_name = prefs.contact_person_name
		if prefs.contact_phone:
			order.contact_phone = prefs.contact_phone
		if has_plan:
			_apply_plan(order, data)
			# Same flags as the app's add_items. Validate runs so ERPNext fills the item
			# details and totals; day coverage is left to the app's checkout, which
			# validates the addresses before payment.
			order.ignore_pricing_rule = 1
			order.flags.rates_set_by_api = True
			order.flags.ignore_addresses = True
		else:
			order.flags.ignore_validate = True
		order.flags.ignore_mandatory = True
		order.save()
		name = order.name

	# Already an app user: hand the order over now, as link_customer_by_mobile would.
	if cust.user:
		frappe.db.set_value("Sales Order", name, "owner", cust.user, update_modified=False)
		_link_addresses_to_user(addresses, cust.user)

	return {
		"name": name,
		"reused": reused,
		# A reused draft only changes when something was entered for it.
		"updated": reused and bool(order),
		"address_count": len(addresses),
		"customer": customer,
		"customer_name": cust.customer_name,
		"mobile_no": cust.mobile_no,
		"user": cust.user,
		"planned": has_plan,
		"dish_plan_pricing": order.dish_plan_pricing if has_plan else None,
		"start_date": order.actual_start_date if has_plan else None,
		"end_date": order.actual_end_date if has_plan else None,
		"delivery_count": len(order.delivery_dates) if has_plan else 0,
		"grand_total": (order.rounded_total or order.grand_total) if has_plan else 0,
		"currency": order.currency if has_plan else None,
	}


def _start_window(plan):
	"""Earliest and latest start dates the app's date picker offers for this plan
	(SelectStartDateCubit), so the two never disagree.

	Earliest: today + 1 + buffer_days, moved later to the plan's own start when it
	is date-limited, else to App Settings' start date when that is in the future.
	The kitchen-buffer floor also keeps the draft clear of update_expired_orders.
	Latest: the plan's end date when date-limited, else a year after the earliest.
	"""
	settings = frappe.get_cached_doc("App Settings")
	today_date = getdate(today())
	earliest = add_days(today_date, 1 + max(cint(settings.buffer_days), 0))

	if plan.has_date_limit and plan.start_date and getdate(plan.start_date) > earliest:
		earliest = getdate(plan.start_date)
	elif settings.start_date and getdate(settings.start_date) > today_date:
		earliest = max(getdate(settings.start_date), earliest)

	if plan.has_date_limit and plan.end_date:
		latest = max(getdate(plan.end_date), today_date, earliest)
	else:
		latest = add_days(earliest, START_WINDOW_DAYS)
	return earliest, latest


def _period_limit(period_type):
	settings = frappe.get_cached_doc("App Settings")
	if period_type == "Week":
		return cint(settings.max_weeks) if cint(settings.max_weeks) >= 1 else DEFAULT_MAX_WEEKS
	if period_type == "Month":
		return cint(settings.max_months) if cint(settings.max_months) >= 1 else DEFAULT_MAX_MONTHS
	return None


def _week_plan_days(week_plan):
	if not week_plan or not frappe.db.exists("Week Plan", week_plan):
		return set()
	return {d.day for d in frappe.get_cached_doc("Week Plan", week_plan).days}


def _new_address_errors(rows):
	"""The add-address form's rules in the app: location, label, zone, street,
	building and unit are required; instructions are optional. The dashboard also
	asks for the address's delivery days, which the app's checkout assigns."""
	errors = []
	for i, row in enumerate(rows or [], start=1):
		row = frappe._dict(row)
		label = (row.address_title or "").strip() or _("New address {0}").format(i)
		missing = [
			title
			for field, title in (
				("address_title", _("Label")),
				("zone", _("Zone")),
				("street_no", _("Street No")),
				("building_no", _("Building No")),
				("unit_no", _("Unit No")),
			)
			if not str(row.get(field) or "").strip()
		]
		if missing:
			errors.append(_("{0}: {1} required.").format(label, ", ".join(missing)))
		if not row.get("delivery_days"):
			errors.append(_("{0}: select at least one delivery day.").format(label))
		try:
			lat, lng = float(row.latitude), float(row.longitude)
			valid = -90 <= lat <= 90 and -180 <= lng <= 180 and not (lat == 0 and lng == 0)
		except (TypeError, ValueError):
			valid = False
		if not valid:
			errors.append(_("{0}: a valid location (latitude and longitude) is required.").format(label))
	return errors


def _preferences(data):
	"""Preferences from the payload, checked against the enabled options the page offers."""
	prefs = frappe._dict(
		allergens=list(dict.fromkeys(data.get("allergens") or [])),
		health_goals=list(dict.fromkeys(data.get("health_goals") or [])),
		contact_person_name=(data.get("contact_person_name") or "").strip(),
		contact_phone=(data.get("contact_phone") or "").strip(),
	)
	if prefs.contact_phone:
		# The app's checkout takes digits only after a fixed +974 prefix and stores just
		# those digits. Unlike the customer's mobile it need not be a mobile — a
		# delivery contact may be a landline — but every Qatar number has 8 digits.
		local = normalize_mobile(prefs.contact_phone)
		if len(local) != 8:
			frappe.throw(_("Delivery contact phone must be 8 digits."), title=_("Cannot create draft"))
		prefs.contact_phone = local
	for doctype, key in (("Allergen", "allergens"), ("Health Goal", "health_goals")):
		if not prefs[key]:
			continue
		enabled = set(frappe.get_all(doctype, filters={"name": ["in", prefs[key]], "enabled": 1}, pluck="name"))
		unknown = [v for v in prefs[key] if v not in enabled]
		if unknown:
			frappe.throw(
				_("{0} not available: {1}").format(_(doctype), ", ".join(map(frappe.utils.escape_html, unknown))),
				title=_("Cannot create draft"),
			)
	# Falsy when nothing was entered, so a reused draft is left alone.
	return prefs if any(prefs.values()) else frappe._dict()


def _open_draft(customer):
	return frappe.db.get_value(
		"Sales Order", {"customer": customer, "docstatus": 0, "is_online": 1, "expired": 0}, "name"
	)


@frappe.whitelist()
def preview_subscription(data):
	"""Price and schedule the subscription without saving anything."""
	_check_access()
	data = frappe._dict(frappe.parse_json(data))
	errors = _plan_errors(data)
	if errors:
		return {"errors": errors}

	order = _make_order(data, data.get("customer") or "Online Customer")

	lines = {}
	for row in order.items:
		line = lines.setdefault(row.meal, {"meal": row.meal, "qty": 0, "rate": flt(row.rate), "amount": 0})
		line["qty"] += flt(row.qty)
		line["amount"] += flt(row.qty) * flt(row.rate)

	return {
		"errors": [],
		"dish_plan_pricing": order.dish_plan_pricing,
		"start_date": order.actual_start_date,
		"end_date": order.actual_end_date,
		"delivery_count": len(order.delivery_dates),
		"lines": list(lines.values()),
		"subtotal": sum(line["amount"] for line in lines.values()),
		**_address_coverage(data, {d.day for d in order.delivery_dates}),
	}


def _plan_errors(data):
	errors = []
	plan_name = data.get("dish_plan")
	if not plan_name or not frappe.db.exists("Dish Plan", plan_name):
		return [_("Select a Dish Plan.")]

	plan = frappe.get_cached_doc("Dish Plan", plan_name)
	if not plan.enabled:
		errors.append(_("Dish Plan {0} is disabled.").format(plan_name))
	if plan.ui_type == MY_WAY_UI_TYPE:
		errors.append(_("MY WAY plans cannot be created from the Subscription Dashboard yet."))

	plan_meals = {m.meal: m for m in plan.meals}
	selected = data.get("meals") or []
	if not selected:
		errors.append(_("Select at least one meal."))
	for meal in selected:
		if meal not in plan_meals:
			errors.append(_("Meal {0} is not part of {1}.").format(meal, plan_name))
	for meal, row in plan_meals.items():
		if row.mandatory and meal not in selected:
			errors.append(_("Meal {0} is mandatory for {1}.").format(meal, plan_name))

	if data.get("week_plan") not in [wp.week_plan for wp in plan.week_plans]:
		errors.append(_("Select a Week Plan of {0}.").format(plan_name))
	elif len(_week_plan_days(data.week_plan)) < MIN_WEEK_PLAN_DAYS:
		errors.append(
			_("Week Plan {0} must deliver at least {1} days a week.").format(data.week_plan, MIN_WEEK_PLAN_DAYS)
		)

	period_type = data.get("period_type")
	period_count = cint(data.get("period_count"))
	limit = _period_limit(period_type)
	if limit is None:
		errors.append(_("Select a period (Week or Month)."))
	elif not 1 <= period_count <= limit:
		errors.append(_("Number of {0}s must be between 1 and {1}.").format(period_type.lower(), limit))

	if not data.get("start_date"):
		errors.append(_("Select a Start Date."))
	else:
		earliest, latest = _start_window(plan)
		if not earliest <= getdate(data.start_date) <= latest:
			errors.append(
				_("Start Date must be between {0} and {1}.").format(
					frappe.format(earliest, "Date"), frappe.format(latest, "Date")
				)
			)

	slot = data.get("delivery_time_slot")
	if not slot:
		errors.append(_("Select a Delivery Time Slot."))
	elif not frappe.db.get_value("Delivery Time Slot", slot, "enabled"):
		errors.append(_("Delivery Time Slot {0} is not available.").format(slot))

	if (data.get("meal_choice") or "User Select Meal") not in MEAL_CHOICES:
		errors.append(_("Select a valid Meal Choice."))

	if not errors:
		pricing = _resolve_pricing(plan_name, selected)
		if not pricing:
			errors.append(_("No Dish Plan Pricing is configured for {0}.").format(plan_name))
		else:
			priced = {m.meal for m in frappe.get_cached_doc("Dish Plan Pricing", pricing).meals}
			for meal in selected:
				if meal not in priced:
					errors.append(_("Dish Plan Pricing {0} has no price for {1}.").format(pricing, meal))

	return errors


def _resolve_pricing(dish_plan, meals):
	"""Same lookup as api.order.add_items: the enabled pricing whose meal set matches
	exactly, else the plan's default pricing."""
	meals = set(meals)
	matches = [
		name
		for name in frappe.get_all(
			"Dish Plan Pricing",
			filters={"dish_plan": dish_plan, "enabled": 1, "docstatus": ["<", 2]},
			pluck="name",
		)
		if {row.meal for row in frappe.get_cached_doc("Dish Plan Pricing", name).meals} == meals
	]
	if len(matches) > 1:
		frappe.throw(
			_("Multiple Dish Plan Pricings found for Dish Plan {0} with meals: {1}. Please fix duplicates.").format(
				dish_plan, ", ".join(sorted(meals))
			)
		)
	return (matches[0] if matches else None) or frappe.db.get_value("Dish Plan", dish_plan, "default_pricing_plan")


def _make_order(data, customer):
	"""An unsaved, planned and priced Sales Order, for preview_subscription."""
	order = frappe.new_doc("Sales Order")
	order.customer = customer
	order.transaction_date = today()
	order.order_type = "Sales"
	_apply_plan(order, data)
	return order


def _apply_plan(order, data):
	"""Put the plan on an order: plan fields, delivery schedule and priced rows.

	Replaces the order's meals and items, so it also re-plans a reused draft.
	"""
	plan = frappe.get_cached_doc("Dish Plan", data.dish_plan)
	plan_meals = {m.meal: m for m in plan.meals}
	selected = [m.meal for m in plan.meals if m.meal in (data.get("meals") or [])]

	order.dish_plan = plan.name
	order.week_plan = data.week_plan
	order.period_type = data.period_type
	order.period_count = cint(data.period_count)
	order.start_date = getdate(data.start_date)
	order.delivery_time_slot = data.delivery_time_slot
	order.meal_choice = data.get("meal_choice") or "User Select Meal"
	order.set("meals", [{"meal": meal} for meal in selected])

	sales_order_delivery(order)

	order.dish_plan_pricing = _resolve_pricing(plan.name, selected)
	pricing = frappe.get_cached_doc("Dish Plan Pricing", order.dish_plan_pricing)
	pricing_meals = {p.meal: p.per_day_price for p in pricing.meals}

	# No items selected: every delivery date gets the meal's min_qty placeholder rows.
	order.set("items", [])
	_add_dish_plan_items(order, [], plan_meals, selected, pricing_meals)


def _get_or_create_customer(data):
	if data.get("customer"):
		if data.customer == "Online Customer" or not frappe.db.exists("Customer", data.customer):
			frappe.throw(_("Select a valid customer."))
		frappe.has_permission("Customer", "read", data.customer, throw=True)
		if frappe.db.get_value("Customer", data.customer, "disabled"):
			frappe.throw(_("Customer {0} is disabled.").format(data.customer))
		return data.customer

	details = frappe._dict(data.get("new_customer") or {})
	customer_name = (details.customer_name or "").strip()
	mobile_no = normalize_mobile(details.mobile_no)
	email_id = (details.email_id or "").strip()

	if not customer_name:
		frappe.throw(_("Customer Name is required."))
	error = mobile_error(mobile_no)
	if error:
		frappe.throw(error)

	existing = frappe.db.get_value("Customer", {"mobile_no": ["in", mobile_variants(mobile_no)]}, "name")
	if existing:
		frappe.throw(
			_("Customer {0} already has mobile no {1}. Select the existing customer instead.").format(
				frappe.bold(existing), mobile_no
			)
		)

	customer = frappe.new_doc("Customer")
	customer.customer_name = customer_name
	customer.customer_type = "Individual"
	customer.gender = details.gender or None
	# Customer.on_update turns these into the primary Contact.
	# With the country code; link_customer_by_mobile matches it against the app's
	# 8-digit User.mobile_no through mobile_variants.
	customer.mobile_no = "+" + COUNTRY_CODE + mobile_no
	customer.email_id = email_id or None
	customer.insert()
	return customer.name


def _resolve_addresses(data, customer, customer_name, mobile_no):
	allowed = set(_customer_address_names(frappe._dict(name=customer, user=frappe.db.get_value("Customer", customer, "user"))))
	names = []
	for name in data.get("addresses") or []:
		if name not in allowed:
			frappe.throw(_("Address {0} does not belong to customer {1}.").format(name, customer))
		names.append(name)

	for row in data.get("new_addresses") or []:
		row = frappe._dict(row)
		address = frappe.new_doc("Address")
		address.address_title = row.address_title or customer_name
		address.address_type = "Shipping"
		address.zone = row.zone
		address.street_no = row.street_no
		address.building_no = row.building_no
		address.unit_no = row.unit_no
		# Same format as the app's add_address.
		address.address_line1 = "Zone {0}, Street No {1}, Building No {2}, Unit No {3}".format(
			row.zone, row.street_no, row.building_no, row.unit_no
		)
		address.city = row.city or "Doha"
		address.country = frappe.db.get_default("country") or "Qatar"
		address.phone = mobile_no
		address.delivery_instructions = row.delivery_instructions
		address.latitude = row.latitude
		address.longitude = row.longitude
		for day in row.delivery_days or []:
			address.append("delivery_days", {"day": day})
		address.append("links", {"link_doctype": "Customer", "link_name": customer})
		address.insert()
		names.append(address.name)

	return names


def _customer_address_names(customer):
	"""Addresses linked to the Customer, plus those the app linked to its User."""
	links = [["Customer", customer.name]]
	if customer.get("user"):
		links.append(["User", customer.user])

	names = []
	for link_doctype, link_name in links:
		for name in frappe.get_all(
			"Address",
			filters=[
				["Dynamic Link", "link_doctype", "=", link_doctype],
				["Dynamic Link", "link_name", "=", link_name],
				["Address", "disabled", "=", 0],
			],
			pluck="name",
		):
			if name not in names:
				names.append(name)
	return names


def _link_addresses_to_user(names, user):
	"""The app lists only addresses linked to the User (api.order.get_addresses)."""
	for name in names:
		address = frappe.get_doc("Address", name)
		if any(link.link_doctype == "User" and link.link_name == user for link in address.links):
			continue
		address.append("links", {"link_doctype": "User", "link_name": user})
		address.flags.ignore_permissions = True
		address.flags.ignore_mandatory = True
		address.save()


def _address_summary(name):
	address = frappe.get_doc("Address", name)
	return {
		"name": address.name,
		"address_title": address.address_title,
		"address_line1": address.address_line1,
		"city": address.city,
		"delivery_instructions": address.get("delivery_instructions"),
		"delivery_days": [d.day for d in address.get("delivery_days") or []],
	}


def _address_coverage(data, needed_days):
	"""Mirror of validate_addresses for addresses that may not exist yet.

	Returns which address delivers on each weekday plus the problems that would make
	the Sales Order's validate hook reject the order.
	"""
	coverage = {day: [] for day in WEEK_DAYS}
	issues = []
	sources = [(frappe.db.get_value("Address", name, "address_title") or name, frappe.get_all("Address Delivery Days", filters={"parent": name, "parenttype": "Address"}, pluck="day"))
		for name in data.get("addresses") or []]
	sources += [((r.get("address_title") or _("New address")), r.get("delivery_days") or [])
		for r in data.get("new_addresses") or []]

	for label, days in sources:
		for day in days:
			if day in coverage:
				coverage[day].append(label)

	if not sources:
		issues.append(_("Add at least one delivery address."))
	for day in WEEK_DAYS:
		if len(coverage[day]) > 1:
			issues.append(_("{0} is set on more than one address: {1}.").format(day, ", ".join(coverage[day])))
		elif day in needed_days and not coverage[day]:
			issues.append(_("No address delivers on {0}.").format(day))

	return {
		"needed_days": [day for day in WEEK_DAYS if day in needed_days],
		"coverage": coverage,
		"address_issues": issues,
	}


# --- Linking a dashboard customer to the app user ---------------------------


def normalize_mobile(mobile_no):
	"""Local 8-digit form of a Qatar mobile number, as the app stores it on the User.

	Staff may type it with the country code ("+974 5551 2345", "0097455512345").
	"""
	digits = "".join(c for c in (mobile_no or "") if c.isdigit())
	if digits.startswith("00"):
		digits = digits[2:]
	if digits.startswith(COUNTRY_CODE) and len(digits) > 8:
		digits = digits[len(COUNTRY_CODE):]
	return digits


def mobile_error(local):
	"""Why a local number is not a Qatar mobile (8 digits, starting 3, 5, 6 or 7), else None."""
	if not local:
		return _("Mobile No is required.")
	if len(local) != 8:
		return _("Mobile No must be 8 digits.")
	if local[0] not in "3567":
		return _("Qatar mobile numbers start with 3, 5, 6 or 7.")
	return None


def mobile_variants(local):
	"""The ways a Customer's mobile_no may hold the same number."""
	return [local, COUNTRY_CODE + local, "+" + COUNTRY_CODE + local, "+" + COUNTRY_CODE + "-" + local]


def link_customer_on_signup(doc, method=None):
	"""User after_insert hook — the app's signup (api.user.verify_otp) creates the User."""
	link_customer_by_mobile(doc.name)


def link_customer_on_login(login_manager):
	"""on_login hook — covers people who already had an app account."""
	link_customer_by_mobile(login_manager.user)


def link_customer_by_mobile(user):
	"""Attach a dashboard-created Customer to the app User with the same mobile number
	and hand that User the Customer's draft subscription.

	The app finds orders by owner and validate_sales_order rejects any order the
	session user does not own, so setting Customer.user alone would leave the draft
	invisible. Deliberately narrow, so it cannot touch anyone else's data:

	* only Website Users (app accounts) that have no Customer yet;
	* only Customers with no User whose mobile matches *and* that hold an open
	  dashboard draft — an ordinary desk Customer with the same number is left alone;
	* exactly one match, never a guess;
	* only draft orders change owner; submitted history is untouched;
	* the Customer's addresses also get a User link so the app lists them.

	Runs inside the app's signup and login, so it must never break them.
	"""
	frappe.db.savepoint("dashboard_link_customer")
	try:
		if not user or frappe.db.get_value("User", user, "user_type") != "Website User":
			return
		if frappe.db.exists("Customer", {"user": user}):
			return

		mobile = normalize_mobile(frappe.db.get_value("User", user, "mobile_no"))
		if not mobile:
			return

		customers = [
			name
			for name in frappe.get_all(
				"Customer",
				filters={
					"mobile_no": ["in", mobile_variants(mobile)],
					"user": ["is", "not set"],
					"disabled": 0,
				},
				pluck="name",
			)
			if _open_draft(name)
		]
		if len(customers) != 1:
			if customers:
				frappe.log_error(
					title="Subscription Dashboard: customer link skipped",
					message="User {0} matches several customers with mobile {1}: {2}".format(
						user, mobile, ", ".join(customers)
					),
				)
			return

		customer = customers[0]
		frappe.db.set_value("Customer", customer, "user", user, update_modified=False)
		for order in frappe.get_all("Sales Order", filters={"customer": customer, "docstatus": 0}, pluck="name"):
			frappe.db.set_value("Sales Order", order, "owner", user, update_modified=False)

		# A bad Address must not undo the customer link above.
		frappe.db.savepoint("dashboard_link_addresses")
		try:
			_link_addresses_to_user(_customer_address_names(frappe._dict(name=customer)), user)
		except Exception:
			frappe.db.rollback(save_point="dashboard_link_addresses")
			frappe.log_error(title="Subscription Dashboard: address link failed")
	except Exception:
		frappe.db.rollback(save_point="dashboard_link_customer")
		frappe.log_error(title="Subscription Dashboard: customer link failed")
