// Page: Subscription Dashboard
// Staff create a subscription on a customer's behalf.
// Three views:
// - New subscription: 1 customer, 2 plan, 3 delivery addresses, 4 preferences; all but
//   the customer optional -> a draft subscription (priced when a plan is picked).
// - Find subscriptions: a customer's subscriptions, to open one.
// - Order workspace (/app/subscription-dashboard/<order>): finish a draft as the app's
//   checkout does (dishes, customer profile, voucher and review, payment), or manage a
//   paid subscription (pause/resume, renew, change dishes). Server API:
//   subscription_workspace.py, which runs the app's own API.
// Server API: savvyeats.savvyeats.page.subscription_dashboard.subscription_dashboard.*

const SWB_API = "savvyeats.savvyeats.page.subscription_dashboard.subscription_dashboard.";
const SWB_WS = "savvyeats.savvyeats.page.subscription_dashboard.subscription_workspace.";
const SWB_NOT_SELECTED = "Item Not Selected";

// Qatar only for now: an 8-digit mobile starting with 3, 5, 6 or 7, sent to the
// server as +974XXXXXXXX.
const SWB_COUNTRY_CODE = "974";

// Mirror of normalize_mobile on the server: the local 8-digit part.
function swb_local_mobile(value) {
	let digits = String(value || "").replace(/\D/g, "");
	if (digits.startsWith("00")) digits = digits.slice(2);
	if (digits.startsWith(SWB_COUNTRY_CODE) && digits.length > 8) digits = digits.slice(SWB_COUNTRY_CODE.length);
	return digits;
}

function swb_mobile_error(local) {
	if (!local) return __("Enter the customer's mobile no.");
	if (local.length !== 8) return __("Mobile no must be 8 digits.");
	if (!/^[3567]/.test(local)) return __("Qatar mobile numbers start with 3, 5, 6 or 7.");
	return null;
}

function swb_format_mobile(value) {
	const local = swb_local_mobile(value);
	return swb_mobile_error(local) ? value : `+${SWB_COUNTRY_CODE} ${local.slice(0, 4)} ${local.slice(4)}`;
}

frappe.pages["subscription-dashboard"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Subscription Dashboard"),
		single_column: true,
	});
	wrapper.dashboard = new SubscriptionDashboard(page, wrapper);
};

frappe.pages["subscription-dashboard"].on_page_show = function (wrapper) {
	wrapper.dashboard && wrapper.dashboard.route();
};

class SubscriptionDashboard {
	constructor(page, wrapper) {
		this.page = page;
		this.$body = $(wrapper).find(".layout-main-section");
		this.currency = frappe.defaults.get_default("currency");
		this.page.set_secondary_action(__("Start Over"), () => this.open_view("new"));
		this.view = "new";

		frappe.call(SWB_API + "get_setup_data").then((r) => {
			this.setup = r.message;
			this.route();
		});
		// Opening another order from inside the page changes only the sub-route.
		frappe.router.on("change", () => {
			if (frappe.get_route()[0] === "subscription-dashboard") this.route();
		});
	}

	// /app/subscription-dashboard opens the current view; /<order> opens its workspace.
	route() {
		if (!this.setup) return;
		const order = frappe.get_route()[1];
		const key = order ? `order:${order}` : `view:${this.view}`;
		if (key === this._route_key) return;
		this._route_key = key;
		if (order) return (this.workspace = new SwbWorkspace(this, decodeURIComponent(order)));
		this.view === "find" ? this.render_find() : this.reset();
	}

	open_view(view) {
		this.view = view;
		this._route_key = null;
		if (frappe.get_route()[1]) return frappe.set_route("subscription-dashboard");
		this.route();
	}

	open_order(name) {
		frappe.set_route("subscription-dashboard", name);
	}

	nav(active) {
		const tab = (view, label) => `<button data-view="${view}" class="${active === view ? "active" : ""}">${label}</button>`;
		return `<div class="swb-nav"><div class="swb-toggle">${tab("new", __("New subscription"))}${tab("find", __("Find subscriptions"))}</div></div>`;
	}

	bind_nav() {
		this.$body.find(".swb-nav [data-view]").on("click", (e) => this.open_view($(e.currentTarget).data("view")));
	}

	// ---------- find subscriptions ----------

	render_find(customer) {
		this.$body.html(`<style>${SWB_CSS}</style>${this.nav("find")}
			<div class="swb-card swb-find">
				<div class="swb-card-head">${__("Find subscriptions")}</div>
				<div class="swb-card-body"><div data-role="find-customer"></div><div data-role="find-list"></div></div>
			</div>`);
		this.bind_nav();
		const $list = this.$body.find('[data-role="find-list"]');
		const fg = new frappe.ui.FieldGroup({
			fields: [
				{
					fieldtype: "Link",
					fieldname: "customer",
					label: __("Customer"),
					options: "Customer",
					get_query: () => ({ filters: { name: ["!=", "Online Customer"], disabled: 0 } }),
					onchange: () => load(),
				},
			],
			body: this.$body.find('[data-role="find-customer"]'),
		});
		fg.make();
		const load = () => {
			const name = fg.get_value("customer");
			this.find_customer = name;
			if (!name) return $list.html("");
			frappe.call(SWB_WS + "get_customer_subscriptions", { customer: name }).then((r) => {
				const rows = r.message || [];
				const esc = frappe.utils.escape_html;
				$list.html(
					rows.length
						? `<table class="swb-lines swb-find-table"><thead><tr><th>${__("Subscription")}</th><th>${__("Plan")}</th><th>${__("Status")}</th><th>${__("Dates")}</th><th>${__("Amount")}</th><th></th></tr></thead><tbody>${rows
								.map(
									(o) => `<tr>
								<td>${esc(o.name)}${o.renewal_of ? ` <span class="swb-tag">${__("Renewal")}</span>` : ""}</td>
								<td>${esc(o.dish_plan || "—")}${o.period_count ? ` · ${o.period_count} ${__(o.period_type || "")}` : ""}</td>
								<td>${swb_status_pill(o)}</td>
								<td>${o.actual_start_date ? `${frappe.datetime.str_to_user(o.actual_start_date)} → ${frappe.datetime.str_to_user(o.actual_end_date)}` : "—"}</td>
								<td>${format_currency(o.rounded_total || o.grand_total, o.currency)}</td>
								<td><button class="btn btn-xs btn-primary" data-open="${esc(o.name)}">${__("Open")}</button></td>
							</tr>`
								)
								.join("")}</tbody></table>`
						: `<div class="swb-muted">${__("No subscriptions for this customer yet.")}</div>`
				);
				$list.find("[data-open]").on("click", (e) => this.open_order($(e.currentTarget).data("open")));
			});
		};
		if (customer || this.find_customer) fg.set_value("customer", customer || this.find_customer);
	}

	reset() {
		this.mode = "new";
		this.customer = null;
		this.meals = new Set();
		this.addresses = new Set();
		this.new_addresses = [];
		this.allergens = new Set();
		this.health_goals = new Set();
		this.preview = null;
		this.render();
	}

	// ---------- layout ----------

	render() {
		this.$body.html(`
			<style>${SWB_CSS}</style>
			${this.nav("new")}
			<div class="swb">
				<div class="swb-main">
					${this.card(1, __("Customer"), `
						<div class="swb-toggle" data-role="mode">
							<button data-mode="new">${__("New customer")}</button>
							<button data-mode="existing">${__("Existing customer")}</button>
						</div>
						<div data-role="customer-new"></div>
						<div data-role="customer-existing"></div>
						<div data-role="customer-profile"></div>`)}
					${this.plan_card()}
					${this.address_card(3)}
					${this.preference_card()}
				</div>
				<div class="swb-side"><div class="swb-card swb-summary" data-role="summary"></div></div>
			</div>
		`);
		this.$ = (role) => this.$body.find(`[data-role="${role}"]`);
		this.bind_nav();

		this.make_customer_section();
		this.make_plan_section();
		this.make_preference_section();
		this.$("add-address").on("click", () => this.edit_new_address());
		this.set_mode("new");
		this.refresh();
	}

	plan_card() {
		return this.card(2, __("Plan (optional)"), `
			<div data-role="plan"></div>
			<div class="swb-label">${__("Meals")}</div>
			<div class="swb-chips" data-role="meals"></div>
			<div class="swb-hint" data-role="plan-hint"></div>`);
	}

	address_card(step) {
		return this.card(step, __("Delivery Addresses (optional)"), `
			<div class="swb-days" data-role="coverage"></div>
			<div class="swb-addresses" data-role="addresses"></div>
			<button class="btn btn-default btn-sm" data-role="add-address">
				${frappe.utils.icon("add", "sm")} ${__("Add address")}
			</button>`);
	}

	preference_card() {
		return this.card(4, __("Preferences (optional)"), `
			<div class="swb-label">${__("Allergens")}</div>
			<div class="swb-chips" data-role="allergens"></div>
			<div class="swb-label">${__("Health Goals")}</div>
			<div class="swb-chips" data-role="health_goals"></div>
			<div data-role="contact"></div>`);
	}

	card(step, title, body) {
		return `<section class="swb-card">
			<div class="swb-card-head"><span class="swb-step">${step}</span>${title}</div>
			<div class="swb-card-body">${body}</div>
		</section>`;
	}

	field_group(role, fields) {
		const fg = new frappe.ui.FieldGroup({ fields, body: this.$(role) });
		fg.make();
		return fg;
	}

	// ---------- 1. customer ----------

	make_customer_section() {
		const changed = () => this.refresh();
		this.new_customer = this.field_group("customer-new", [
			{ fieldtype: "Data", fieldname: "customer_name", label: __("Full Name"), reqd: 1, onchange: changed },
			{ fieldtype: "Data", fieldname: "mobile_no", label: __("Mobile No"), reqd: 1, description: __("Qatar mobile, 8 digits") },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Data", fieldname: "email_id", label: __("Email"), options: "Email" },
			{ fieldtype: "Link", fieldname: "gender", label: __("Gender"), options: "Gender" },
		]);
		const mobile = this.new_customer.get_field("mobile_no");
		mobile.$input
			.attr({ inputmode: "numeric", autocomplete: "tel-national", placeholder: "5555 1234" })
			.wrap('<div class="swb-phone"></div>')
			.before(`<span>+${SWB_COUNTRY_CODE}</span>`)
			.on("input", () => {
				// Digits only, and a pasted "+974 5555 1234" keeps just the local part.
				const local = swb_local_mobile(mobile.$input.val()).slice(0, 8);
				if (mobile.$input.val() !== local) mobile.$input.val(local);
				mobile.$wrapper.toggleClass("has-error", local.length === 8 && !!swb_mobile_error(local));
				this.refresh();
			})
			.on("blur", () => mobile.$wrapper.toggleClass("has-error", !!mobile.$input.val() && !!swb_mobile_error(this.new_mobile())));
		this.existing_customer = this.field_group("customer-existing", [
			{
				fieldtype: "Link",
				fieldname: "customer",
				label: __("Customer"),
				options: "Customer",
				reqd: 1,
				get_query: () => ({ filters: { name: ["!=", "Online Customer"], disabled: 0 } }),
				onchange: () => this.load_customer(),
			},
		]);
		this.$("mode").on("click", "button", (e) => this.set_mode($(e.currentTarget).data("mode")));
	}

	new_mobile() {
		return swb_local_mobile(this.new_customer.get_field("mobile_no").$input.val());
	}

	// Read from the input, not the control value, which only updates on change.
	new_customer_values() {
		const local = this.new_mobile();
		return { ...(this.new_customer.get_values(true) || {}), mobile_no: local ? `+${SWB_COUNTRY_CODE}${local}` : "" };
	}

	set_mode(mode) {
		this.mode = mode;
		this.$("mode").find("button").each((_, b) => $(b).toggleClass("active", $(b).data("mode") === mode));
		this.$("customer-new").toggle(mode === "new");
		this.$("customer-existing").toggle(mode === "existing");
		if (mode === "new") {
			this.customer = null;
			this.addresses.clear();
		} else {
			this.load_customer();
		}
		this.refresh();
	}

	load_customer() {
		const name = this.existing_customer.get_value("customer");
		if (!name) {
			this.customer = null;
			this.addresses.clear();
			return this.refresh();
		}
		if (this.customer && this.customer.name === name) return;
		frappe.call(SWB_API + "get_customer_details", { customer: name }).then((r) => {
			this.customer = r.message;
			this.addresses = new Set(this.customer.addresses.length === 1 ? [this.customer.addresses[0].name] : []);
			this.refresh();
		});
	}

	render_customer_profile() {
		const c = this.mode === "existing" && this.customer;
		this.$("customer-profile").html(
			c
				? `<div class="swb-profile">
					<div class="swb-avatar">${frappe.get_abbr(c.customer_name)}</div>
					<div>
						<div class="swb-strong">${frappe.utils.escape_html(c.customer_name)}</div>
						<div class="swb-muted">${[c.mobile_no && swb_format_mobile(c.mobile_no), c.email_id].filter(Boolean).map(frappe.utils.escape_html).join(" · ") || __("No contact details")}</div>
						<div class="swb-small">${
							c.user
								? `<span class="indicator-pill green">${__("App account linked")}</span>`
								: !c.mobile_no
									? `<span class="indicator-pill red">${__("No mobile no — cannot link to the app")}</span>`
									: swb_mobile_error(swb_local_mobile(c.mobile_no))
										? `<span class="indicator-pill red">${__("Not a valid Qatar mobile no — cannot link to the app")}</span>`
										: `<span class="indicator-pill orange">${__("No app account yet — links on signup with {0}", [frappe.utils.escape_html(swb_format_mobile(c.mobile_no))])}</span>`
						}</div>
					</div>
					<a class="swb-muted" href="/app/customer/${encodeURIComponent(c.name)}" target="_blank">${__("Open")}</a>
				</div>`
				: ""
		);
	}

	// ---------- 2. plan ----------

	make_plan_section() {
		const s = this.setup;
		const changed = () => this.refresh();
		this.plan = this.field_group("plan", [
			{
				fieldtype: "Select",
				fieldname: "dish_plan",
				label: __("Dish Plan"),
				reqd: 1,
				options: [{ label: "", value: "" }].concat(s.dish_plans.map((p) => ({ label: p.label, value: p.name }))),
				onchange: () => this.on_plan_change(),
			},
			{ fieldtype: "Select", fieldname: "week_plan", label: __("Week Plan"), reqd: 1, onchange: changed },
			{
				fieldtype: "Select",
				fieldname: "delivery_time_slot",
				label: __("Delivery Time Slot"),
				reqd: 1,
				options: [""].concat(s.delivery_time_slots.map((t) => t.name)),
				onchange: changed,
			},
			{ fieldtype: "Column Break" },
			{
				fieldtype: "Select",
				fieldname: "period_type",
				label: __("Period"),
				reqd: 1,
				options: ["Week", "Month"],
				default: "Week",
				onchange: changed,
			},
			{ fieldtype: "Int", fieldname: "period_count", label: __("Number of Periods"), reqd: 1, default: 1, onchange: changed },
			{
				fieldtype: "Date",
				fieldname: "start_date",
				label: __("Start Date"),
				reqd: 1,
				default: frappe.datetime.add_days(frappe.datetime.get_today(), 1 + (s.buffer_days || 0)),
				onchange: changed,
			},
			{
				fieldtype: "Select",
				fieldname: "meal_choice",
				label: __("Meal Choice"),
				options: ["User Select Meal", "Savvy Choice"],
				default: "User Select Meal",
				onchange: changed,
			},
		]);
		this.$("meals").on("click", ".swb-chip", (e) => {
			const $c = $(e.currentTarget);
			if ($c.hasClass("locked")) return;
			this.toggle(this.meals, $c.data("value"));
			this.refresh();
		});
	}

	current_plan() {
		const name = this.plan.get_value("dish_plan");
		return this.setup.dish_plans.find((p) => p.name === name);
	}

	on_plan_change() {
		const plan = this.current_plan();
		this.meals = new Set(plan ? plan.meals.filter((m) => m.mandatory).map((m) => m.meal) : []);
		const weeks = plan ? plan.week_plans.map((w) => w.name) : [];
		this.plan.set_df_property("week_plan", "options", [""].concat(weeks));
		this.plan.set_value("week_plan", weeks.length === 1 ? weeks[0] : "");
		if (plan) {
			// Keep the picked date when it is inside the plan's window, else move it to
			// the earliest date the app would offer.
			const current = this.plan.get_value("start_date");
			if (!current || current < plan.earliest_start || current > plan.latest_start) {
				this.plan.set_value("start_date", plan.earliest_start);
			}
		}
		this.refresh();
	}

	render_meals() {
		const plan = this.current_plan();
		if (!plan) {
			this.$("meals").html(`<span class="swb-muted">${__("Select a dish plan first.")}</span>`);
			this.$("plan-hint").html("");
			return;
		}
		this.$("meals").html(
			plan.meals
				.map((m) => {
					const on = this.meals.has(m.meal);
					return `<span class="swb-chip ${on ? "on" : ""} ${m.mandatory ? "locked" : ""}" data-value="${frappe.utils.escape_html(m.meal)}"
						title="${m.mandatory ? __("Mandatory for this plan") : ""}">
						${frappe.utils.escape_html(m.meal)} <small>×${m.min_qty}/${__("day")}</small>
						${m.mandatory ? frappe.utils.icon("lock", "xs") : ""}
					</span>`;
				})
				.join("")
		);
		const week = plan.week_plans.find((w) => w.name === this.plan.get_value("week_plan"));
		const bits = [`${plan.min_calories}–${plan.max_calories} kcal`];
		if (week) bits.push(__("Delivers {0}", [week.days.map((d) => d.slice(0, 3)).join(", ")]));
		bits.push(__("Starts {0} – {1}", [frappe.datetime.str_to_user(plan.earliest_start), frappe.datetime.str_to_user(plan.latest_start)]));
		const limit = this.plan.get_value("period_type") === "Month" ? this.setup.max_months : this.setup.max_weeks;
		if (limit) bits.push(__("Max {0} {1}(s)", [limit, __(this.plan.get_value("period_type") || "Week").toLowerCase()]));
		this.$("plan-hint").html(bits.join(" · "));
	}

	// ---------- 3. addresses ----------

	edit_new_address(index) {
		const existing = index !== undefined ? this.new_addresses[index] : null;
		const free_days = this.uncovered_days();
		const d = new frappe.ui.Dialog({
			title: existing ? __("Edit Address") : __("New Delivery Address"),
			fields: [
				{ fieldtype: "Data", fieldname: "address_title", label: __("Label"), reqd: 1, description: __("e.g. Home, Office") },
				{ fieldtype: "Data", fieldname: "zone", label: __("Zone"), reqd: 1 },
				{ fieldtype: "Data", fieldname: "street_no", label: __("Street No"), reqd: 1 },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "city", label: __("City"), default: "Doha" },
				{ fieldtype: "Data", fieldname: "building_no", label: __("Building No"), reqd: 1 },
				{ fieldtype: "Data", fieldname: "unit_no", label: __("Unit No"), reqd: 1 },
				{ fieldtype: "Section Break" },
				{
					fieldtype: "MultiCheck",
					fieldname: "delivery_days",
					label: __("Delivery Days"),
					reqd: 1,
					columns: 4,
					options: this.setup.week_days.map((day) => ({
						label: __(day),
						value: day,
						checked: existing ? existing.delivery_days.includes(day) : free_days.includes(day),
					})),
				},
				{ fieldtype: "Small Text", fieldname: "delivery_instructions", label: __("Delivery Instructions") },
				{ fieldtype: "Section Break", label: __("Location") },
				{ fieldtype: "Data", fieldname: "latitude", label: __("Latitude"), reqd: 1, description: __("e.g. 25.2854") },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "longitude", label: __("Longitude"), reqd: 1, description: __("e.g. 51.5310") },
			],
			primary_action_label: existing ? __("Update") : __("Add"),
			primary_action: (values) => {
				if (!values.delivery_days || !values.delivery_days.length) {
					frappe.msgprint(__("Select at least one delivery day."));
					return;
				}
				// Same check as the app's location picker: a real point, not 0,0.
				const lat = Number(values.latitude);
				const lng = Number(values.longitude);
				if (!Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180 || (lat === 0 && lng === 0)) {
					frappe.msgprint(__("Enter a valid latitude and longitude for the address."));
					return;
				}
				if (existing) this.new_addresses[index] = values;
				else this.new_addresses.push(values);
				d.hide();
				this.refresh();
			},
		});
		// delivery_days is pre-checked through the MultiCheck options above.
		if (existing) d.set_values((({ delivery_days, ...rest }) => rest)(existing));
		d.show();
	}

	uncovered_days() {
		const p = this.local_coverage();
		return (this.plan_needed_days() || this.setup.week_days).filter((day) => !p || !p.coverage[day].length);
	}

	render_addresses() {
		const existing = (this.mode === "existing" && this.customer && this.customer.addresses) || [];
		const day_pills = (days) =>
			`<div class="swb-mini-days">${this.setup.week_days
				.map((day) => `<span class="${days.includes(day) ? "on" : ""}">${__(day).slice(0, 2)}</span>`)
				.join("")}</div>`;
		const esc = frappe.utils.escape_html;

		const cards = existing.map((a) => {
			const on = this.addresses.has(a.name);
			return `<label class="swb-address ${on ? "on" : ""}">
				<input type="checkbox" data-address="${esc(a.name)}" ${on ? "checked" : ""}>
				<div class="swb-address-body">
					<div class="swb-strong">${esc(a.address_title || a.name)}</div>
					<div class="swb-muted">${esc(a.address_line1 || "")}</div>
					${day_pills(a.delivery_days)}
				</div>
			</label>`;
		});
		this.new_addresses.forEach((a, i) => {
			cards.push(`<div class="swb-address on">
				<div class="swb-address-body">
					<div class="swb-strong">${esc(a.address_title || __("New address"))} <span class="swb-tag">${__("New")}</span></div>
					<div class="swb-muted">${esc(__("Zone {0}, Street {1}, Building {2}", [a.zone, a.street_no, a.building_no]))}${a.unit_no ? esc(", " + __("Unit {0}", [a.unit_no])) : ""}</div>
					${day_pills(a.delivery_days)}
					<div class="swb-address-actions">
						<a data-edit="${i}">${__("Edit")}</a>
						<a data-remove="${i}">${__("Remove")}</a>
					</div>
				</div>
			</div>`);
		});

		this.$("addresses").html(cards.join("") || `<div class="swb-muted">${__("No addresses yet — add one to cover the delivery days.")}</div>`);
		this.$("addresses").find("input[data-address]").on("change", (e) => {
			this.toggle(this.addresses, $(e.currentTarget).data("address"));
			this.refresh();
		});
		this.$("addresses").find("[data-edit]").on("click", (e) => this.edit_new_address(cint($(e.currentTarget).data("edit"))));
		this.$("addresses").find("[data-remove]").on("click", (e) => {
			this.new_addresses.splice(cint($(e.currentTarget).data("remove")), 1);
			this.refresh();
		});
	}

	// Coverage is worked out here from the picked addresses, without waiting on the
	// server. The needed days are the chosen week plan's; with no plan, every day an
	// address covers counts as needed.
	local_coverage() {
		const existing = ((this.mode === "existing" && this.customer && this.customer.addresses) || []).filter((a) =>
			this.addresses.has(a.name)
		);
		const sources = existing
			.map((a) => [a.address_title || a.name, a.delivery_days])
			.concat(this.new_addresses.map((a) => [a.address_title || __("New address"), a.delivery_days || []]));
		const needed_days = this.plan_needed_days();
		if (!sources.length && !needed_days) return null;

		const coverage = Object.fromEntries(this.setup.week_days.map((day) => [day, []]));
		sources.forEach(([label, days]) => days.forEach((day) => coverage[day] && coverage[day].push(label)));
		return { coverage, needed_days };
	}

	// Delivery weekdays of the picked week plan, or null while no plan is picked.
	plan_needed_days() {
		const plan = this.current_plan();
		const week = plan && plan.week_plans.find((w) => w.name === this.plan.get_value("week_plan"));
		return week ? week.days : null;
	}

	// Needed days no picked address delivers on. Not a blocker: the app checks
	// coverage at checkout and the customer can add addresses there.
	missing_days() {
		const needed = this.plan_needed_days();
		if (!needed) return [];
		const p = this.local_coverage();
		return needed.filter((day) => !p.coverage[day].length);
	}

	address_errors() {
		const p = this.local_coverage();
		if (!p) return [];
		return this.setup.week_days
			.filter((day) => p.coverage[day].length > 1)
			.map((day) => frappe.utils.escape_html(__("{0} is set on more than one address: {1}.", [__(day), p.coverage[day].join(", ")])));
	}

	render_coverage() {
		const p = this.local_coverage();
		if (!p || !p.coverage) {
			this.$("coverage").html("");
			return;
		}
		this.$("coverage").html(
			this.setup.week_days
				.map((day) => {
					const owners = p.coverage[day];
					const needed = p.needed_days ? p.needed_days.includes(day) : owners.length > 0;
					const state = owners.length > 1 ? "clash" : needed ? (owners.length ? "ok" : "missing") : "off";
					const tip = owners.length ? owners.join(", ") : needed ? __("No address") : __("No delivery");
					return `<div class="swb-day ${state}" title="${frappe.utils.escape_html(tip)}">
						<b>${__(day).slice(0, 3)}</b><small>${frappe.utils.escape_html(owners[0] || (needed ? __("missing") : "—"))}</small>
					</div>`;
				})
				.join("")
		);
	}

	// ---------- 4. preferences ----------

	make_preference_section() {
		["allergens", "health_goals"].forEach((key) => {
			this.$(key)
				.html(
					this.setup[key].length
						? this.setup[key].map((v) => `<span class="swb-chip" data-value="${frappe.utils.escape_html(v)}">${frappe.utils.escape_html(v)}</span>`).join("")
						: `<span class="swb-muted">${__("None configured")}</span>`
				)
				.on("click", ".swb-chip", (e) => {
					const $c = $(e.currentTarget);
					this.toggle(this[key], $c.data("value"));
					$c.toggleClass("on", this[key].has($c.data("value")));
					this.render_draft_summary();
				});
		});
		// The summary shows whether a reused draft will be updated, which these change.
		const changed = () => this.render_draft_summary();
		this.contact = this.field_group("contact", [
			{
				fieldtype: "Data",
				fieldname: "contact_person_name",
				label: __("Delivery Contact Person"),
				description: __("Leave empty to keep the customer's own name and mobile"),
				onchange: changed,
			},
			{ fieldtype: "Column Break" },
			{ fieldtype: "Data", fieldname: "contact_phone", label: __("Contact Phone"), description: __("8 digits") },
		]);
		const phone = this.contact.get_field("contact_phone");
		phone.$input
			.attr({ inputmode: "numeric", placeholder: "5555 1234" })
			.wrap('<div class="swb-phone"></div>')
			.before(`<span>+${SWB_COUNTRY_CODE}</span>`)
			.on("input", () => {
				const local = swb_local_mobile(phone.$input.val()).slice(0, 8);
				if (phone.$input.val() !== local) phone.$input.val(local);
				changed();
			});
	}

	// ---------- payload / preview ----------

	plan_payload() {
		const plan = this.plan.get_values(true) || {};
		return {
			dish_plan: plan.dish_plan,
			meals: [...this.meals],
			week_plan: plan.week_plan,
			period_type: plan.period_type,
			period_count: plan.period_count,
			start_date: plan.start_date,
			delivery_time_slot: plan.delivery_time_slot,
			meal_choice: plan.meal_choice,
		};
	}

	preference_payload() {
		const contact = this.contact.get_values(true) || {};
		return {
			allergens: [...this.allergens],
			health_goals: [...this.health_goals],
			contact_person_name: contact.contact_person_name,
			// Read from the input, not the control value, which only updates on change.
			contact_phone: swb_local_mobile(this.contact.get_field("contact_phone").$input.val()),
		};
	}

	// Digits only and 8 long, as the server checks; a landline is fine here.
	preference_errors() {
		const phone = this.preference_payload().contact_phone;
		return phone && phone.length !== 8 ? [__("Delivery contact phone must be 8 digits.")] : [];
	}

	// What create_draft_subscription takes; preview reads the plan part of it.
	payload() {
		return {
			customer: this.payload_customer(),
			new_customer: this.mode === "new" ? this.new_customer_values() : null,
			addresses: [...this.addresses],
			new_addresses: this.new_addresses,
			...this.preference_payload(),
			// No dish_plan = no plan: the server opens the draft without one.
			...(this.current_plan() ? this.plan_payload() : {}),
		};
	}

	customer_errors() {
		if (this.mode === "existing") {
			if (!this.customer) return [__("Select a customer.")];
			if (!this.customer.user) {
				if (!this.customer.mobile_no) return [__("Add a mobile no to this customer first, so the draft can reach their app.")];
				if (swb_mobile_error(swb_local_mobile(this.customer.mobile_no))) {
					return [
						__("Mobile no {0} on this customer is not a valid Qatar mobile. Fix it on the customer first, so the draft can reach their app.", [
							frappe.utils.escape_html(this.customer.mobile_no),
						]),
					];
				}
			}
			return [];
		}
		const c = this.new_customer.get_values(true) || {};
		const errors = [];
		if (!c.customer_name) errors.push(__("Enter the customer's full name."));
		const mobile_error = swb_mobile_error(this.new_mobile());
		if (mobile_error) errors.push(mobile_error);
		return errors;
	}

	// Re-render what depends on local state now, then re-price on the server.
	refresh() {
		this.render_customer_profile();
		this.render_addresses();
		this.render_coverage();
		this.render_meals();

		// Until the new preview lands, the shown price is for the previous inputs.
		this.preview_pending = !!this.plan.get_value("dish_plan");
		this.render_draft_summary();

		clearTimeout(this._preview_timer);
		this._preview_timer = setTimeout(() => this.fetch_preview(), 350);
	}

	fetch_preview() {
		const payload = this.payload();
		if (!payload.dish_plan) {
			this._preview_seq = (this._preview_seq || 0) + 1; // drop any in-flight preview
			this.preview = null;
			this.preview_pending = false;
			return this.render_draft_summary();
		}
		const seq = (this._preview_seq = (this._preview_seq || 0) + 1);
		frappe.call({ method: SWB_API + "preview_subscription", args: { data: payload } }).then((r) => {
			if (seq !== this._preview_seq) return; // a newer request is in flight
			this.preview = r.message;
			this.preview_pending = false;
			this.render_coverage();
			this.render_draft_summary();
		});
	}

	// ---------- summary / create ----------

	render_draft_summary() {
		const esc = frappe.utils.escape_html;
		const c = this.mode === "existing" ? this.customer : this.new_customer_values();
		const fmt = (v) => format_currency(v, this.currency);
		const plan = this.current_plan();
		const p = plan && !this.preview_pending ? this.preview : null;
		const priced = p && !(p.errors || []).length;
		// Server messages can carry staff-typed text: escape them.
		const missing = this.missing_days();
		const draft = this.mode === "existing" && this.customer && this.customer.draft_order;
		const address_count = this.addresses.size + this.new_addresses.length;
		const errors = [...this.customer_errors(), ...this.address_errors(), ...this.preference_errors(), ...((p && p.errors) || []).map(esc)];
		// The app's checkout needs every delivery day covered. With addresses given that
		// is checked here; with none the customer adds them in the app.
		if (address_count && missing.length) {
			errors.push(esc(__("No address delivers on {0}.", [missing.map((d) => __(d)).join(", ")])));
		}
		const prefs = this.preference_payload();
		const has_prefs = !!(prefs.allergens.length || prefs.health_goals.length || prefs.contact_person_name || prefs.contact_phone);
		const updates = address_count || plan || has_prefs;
		const list = (values) => values.length && esc(values.join(", "));
		const row = (label, value) => `<div class="swb-row"><span>${label}</span><span>${value || "—"}</span></div>`;

		this.$("summary").html(`
			<div class="swb-card-head">${__("Draft Subscription")}</div>
			<div class="swb-card-body">
				${row(__("Customer"), c && c.customer_name && esc(c.customer_name))}
				${row(__("Mobile No"), c && c.mobile_no && esc(swb_format_mobile(c.mobile_no)))}
				${row(__("Plan"), plan && esc(plan.label))}
				${plan ? row(__("Pricing"), priced && esc(p.dish_plan_pricing)) : ""}
				${plan ? row(__("Dates"), priced && `${frappe.datetime.str_to_user(p.start_date)} → ${frappe.datetime.str_to_user(p.end_date)}`) : ""}
				${plan ? row(__("Deliveries"), priced && p.delivery_count) : ""}
				${row(__("Addresses"), address_count)}
				${row(__("Allergens"), list(prefs.allergens))}
				${row(__("Health Goals"), list(prefs.health_goals))}
				${draft ? row(__("Open draft"), `<a href="/app/sales-order/${encodeURIComponent(draft)}">${esc(draft)}</a>`) : ""}
				${
					priced
						? `<table class="swb-lines">
							<thead><tr><th>${__("Meal")}</th><th>${__("Qty")}</th><th>${__("Rate")}</th><th>${__("Amount")}</th></tr></thead>
							<tbody>${p.lines.map((l) => `<tr><td>${esc(l.meal)}</td><td>${l.qty}</td><td>${fmt(l.rate)}</td><td>${fmt(l.amount)}</td></tr>`).join("")}</tbody>
						</table>
						<div class="swb-total"><span>${__("Subtotal")}</span><span>${fmt(p.subtotal)}</span></div>
						<div class="swb-muted swb-small">${__("Taxes and discounts are applied when the draft is saved. Every meal starts as \"Item Not Selected\"; the customer picks dishes in the app.")}</div>`
						: plan && this.preview_pending
							? `<div class="swb-muted swb-small">${__("Pricing…")}</div>`
							: ""
				}
				<div class="swb-muted swb-small">${
					draft
						? updates
							? __("This customer already has an open draft; it will be reused, and what you entered here replaces its plan, addresses or preferences.")
							: __("This customer already has an open draft; it will be reused.")
						: plan
							? __("A priced draft is created. The customer picks dishes and pays in the app after signing up with this mobile number.")
							: __("A draft without a plan is created. The customer finishes the plan and payment in the app after signing up with this mobile number.")
				}</div>
				${
					!address_count && plan
						? `<div class="swb-muted swb-small">${esc(__("No delivery address yet — the customer adds one in the app before paying."))}</div>`
						: ""
				}
				${errors.length ? `<ul class="swb-blockers">${errors.map((e) => `<li>${e}</li>`).join("")}</ul>` : ""}
				<button class="btn btn-primary btn-block" data-role="create" ${errors.length || (plan && !priced) ? "disabled" : ""}>
					${draft ? (updates ? __("Update Existing Draft") : __("Use Existing Draft")) : __("Create Draft Subscription")}
				</button>
			</div>
		`);
		this.$("create").on("click", () => this.create_draft());
	}

	create_draft() {
		frappe.call({
			method: SWB_API + "create_draft_subscription",
			args: { data: this.payload() },
			freeze: true,
			freeze_message: __("Creating draft subscription…"),
		}).then((r) => r.message && this.render_draft_success(r.message));
	}

	payload_customer() {
		return this.mode === "existing" ? this.existing_customer.get_value("customer") || null : null;
	}

	render_draft_success(o) {
		const esc = frappe.utils.escape_html;
		const fmt = (v) => format_currency(v, o.currency);
		this.$body.html(`
			<style>${SWB_CSS}</style>
			<div class="swb-card swb-success">
				<div class="swb-success-icon">${frappe.utils.icon("check", "lg")}</div>
				<h3>${o.reused ? (o.updated ? __("Existing draft updated") : __("Draft already exists")) : __("Draft subscription created")}</h3>
				<p class="swb-muted">${__("{0} is a draft for {1}.", [this.order_anchor(o.name), `<b>${esc(o.customer_name)}</b>`])}${
					o.address_count ? " " + __("{0} delivery address(es) attached.", [o.address_count]) : ""
				}</p>
				${
					o.planned
						? `<div class="swb-success-grid">
							<div><small>${__("Pricing")}</small><b>${esc(o.dish_plan_pricing)}</b></div>
							<div><small>${__("Dates")}</small><b>${frappe.datetime.str_to_user(o.start_date)} → ${frappe.datetime.str_to_user(o.end_date)}</b></div>
							<div><small>${__("Deliveries")}</small><b>${o.delivery_count}</b></div>
							<div><small>${__("Grand Total")}</small><b>${fmt(o.grand_total)}</b></div>
						</div>`
						: ""
				}
				<p class="swb-muted">${
					o.user
						? __("The customer already has an app account — the draft is in their app now.")
						: __("It appears in the app once the customer signs up or logs in with mobile no {0}.", [`<b>${esc(swb_format_mobile(o.mobile_no || ""))}</b>`])
				}</p>
				${this.order_link_box(o.name)}
				<div class="swb-success-actions">
					<button class="btn btn-primary" data-role="continue">${__("Continue: dishes, profile and payment")}</button>
					<a class="btn btn-default" href="/app/sales-order/${encodeURIComponent(o.name)}">${__("Open Subscription")}</a>
					<button class="btn btn-default" data-role="again">${__("Create another")}</button>
				</div>
			</div>
		`);
		this.$body.find('[data-role="again"]').on("click", () => this.reset());
		this.$body.find('[data-role="continue"]').on("click", () => this.open_order(o.name));
		this.bind_order_link(o.name);
	}

	// ---------- order link (success screens) ----------

	order_url(name) {
		return `${window.location.origin}/app/sales-order/${encodeURIComponent(name)}`;
	}

	order_anchor(name) {
		return `<a class="swb-strong" href="/app/sales-order/${encodeURIComponent(name)}">${frappe.utils.escape_html(name)}</a>`;
	}

	order_link_box(name) {
		return `<div class="swb-link">
			<input type="text" readonly value="${frappe.utils.escape_html(this.order_url(name))}" data-role="order-url">
			<button class="btn btn-default btn-sm" data-role="copy-link">${frappe.utils.icon("link-url", "sm")} ${__("Copy link")}</button>
		</div>`;
	}

	bind_order_link(name) {
		this.$body.find('[data-role="order-url"]').on("focus", (e) => e.currentTarget.select());
		this.$body.find('[data-role="copy-link"]').on("click", () => frappe.utils.copy_to_clipboard(this.order_url(name)));
	}

	toggle(set, value) {
		set.has(value) ? set.delete(value) : set.add(value);
	}
}

// ---------- order workspace ----------
// Finishes a draft the way the app's checkout does, or manages a paid subscription.
// Every action runs the app's own API on the server (subscription_workspace.py).

class SwbWorkspace {
	constructor(dashboard, name) {
		this.d = dashboard;
		this.name = name;
		this.$body = dashboard.$body;
		this.load();
	}

	call(method, args = {}, freeze) {
		return frappe
			.call({ method: SWB_WS + method, args: { order: this.name, ...args }, freeze: !!freeze, freeze_message: freeze || "" })
			.then((r) => r.message);
	}

	load() {
		return this.call("get_order").then((o) => {
			this.o = o;
			this.opts = null;
			this.render();
		});
	}

	fmt(v) {
		return format_currency(v, this.o.currency);
	}

	date(v) {
		return v ? frappe.datetime.str_to_user(v) : "—";
	}

	render() {
		const o = this.o;
		const esc = frappe.utils.escape_html;
		const draft = o.docstatus === 0;
		this.$body.html(`
			<style>${SWB_CSS}</style>
			${this.d.nav("order")}
			<div class="swb-card swb-ws-head">
				<div class="swb-card-body">
					<div class="swb-ws-title">
						<div>
							<h4>${esc(o.name)} ${swb_status_pill(o)}</h4>
							<div class="swb-muted">${esc(o.customer_name)} · ${esc(o.dish_plan || __("No plan"))}${
								o.period_count ? ` · ${o.period_count} ${__(o.period_type || "")}` : ""
							} · ${this.date(o.actual_start_date)} → ${this.date(o.actual_end_date)}</div>
						</div>
						<div class="swb-ws-actions">
							<button class="btn btn-default btn-sm" data-role="back">${__("All subscriptions of this customer")}</button>
							<a class="btn btn-default btn-sm" href="/app/sales-order/${encodeURIComponent(o.name)}">${__("Open Sales Order")}</a>
						</div>
					</div>
					${
						o.my_way
							? `<div class="swb-blockers">${__("MY WAY plans are finished in the app for now: the dashboard does not build them yet.")}</div>`
							: ""
					}
				</div>
			</div>
			<div class="swb-ws">${
				draft
					? `${this.section("dishes", 1, __("Meal setup and dishes"))}
					   ${this.section("profile", 2, __("Customer profile"))}
					   ${this.section("review", 3, __("Review and voucher"))}
					   ${this.section("payment", 4, __("Payment"))}`
					: `${this.section("overview", 1, __("Subscription"))}
					   ${this.section("pause", 2, __("Pause or resume"))}
					   ${this.section("renew", 3, __("Renew"))}
					   ${this.section("swap", 4, __("Change dishes"))}
					   ${this.section("profile", 5, __("Customer profile"))}`
			}</div>`);
		this.d.bind_nav();
		this.$body.find('[data-role="back"]').on("click", () => {
			this.d.find_customer = o.customer;
			this.d.open_view("find");
		});
		this.$ = (role) => this.$body.find(`[data-ws="${role}"]`);

		if (draft) {
			this.render_dishes();
			this.render_profile();
			this.render_review();
			this.render_payment();
		} else {
			this.render_overview();
			this.render_pause();
			this.render_renew();
			this.render_swap();
			this.render_profile();
		}
	}

	section(role, step, title) {
		return `<section class="swb-card"><div class="swb-card-head"><span class="swb-step">${step}</span>${title}</div><div class="swb-card-body" data-ws="${role}"></div></section>`;
	}

	// ---------- 1. meal setup and dishes (draft) ----------

	render_dishes() {
		const o = this.o;
		const $s = this.$("dishes");
		if (o.my_way) return $s.html(`<div class="swb-muted">${__("Not available for MY WAY plans yet.")}</div>`);
		if (!o.dish_plan) return $s.html(`<div class="swb-muted">${__("This draft has no plan. Start over and choose a plan first.")}</div>`);
		const savvy = o.meal_choice === "Savvy Choice";
		$s.html(`
			<div class="swb-toggle" data-role="choice">
				<button data-choice="User Select Meal" class="${savvy ? "" : "active"}">${__("Customer's dishes (I'll pick)")}</button>
				<button data-choice="Savvy Choice" class="${savvy ? "active" : ""}">${__("Savvy's Choice")}</button>
			</div>
			<div data-role="picker"></div>`);
		$s.find("[data-choice]").on("click", (e) => {
			const choice = $(e.currentTarget).data("choice");
			if (choice === o.meal_choice || (choice === "User Select Meal" && !savvy)) return;
			const go = () => this.call("set_meal_choice", { meal_choice: choice }, __("Saving…")).then((d) => ((this.o = d), this.render()));
			choice === "Savvy Choice" && this.has_dishes()
				? frappe.confirm(__("Savvy's Choice clears the dishes picked so far; the team curates the menu instead. Continue?"), go)
				: go();
		});
		if (savvy) {
			return $s
				.find('[data-role="picker"]')
				.html(`<p class="swb-muted">${__("Our team will curate the customer's meals from their preferences before the first delivery, and they are notified 24 hours before it. No dishes to pick here.")}</p>`);
		}
		$s.find('[data-role="picker"]').html(`<div class="swb-muted">${__("Loading the menu…")}</div>`);
		this.call("get_dish_options").then((opts) => {
			this.opts = opts;
			this.init_selection();
			this.render_picker();
		});
	}

	has_dishes() {
		return this.o.items.some((i) => i.item_code !== SWB_NOT_SELECTED);
	}

	item_name(day, meal, code) {
		if (!meal) return (this.opts.addons.find((a) => a.item_code === code) || {}).item_name || code;
		return ((this.opts.dates[day] || {})[meal] || []).find((x) => x.item_code === code)?.item_name || code;
	}

	// The order's dishes; with none picked yet, one default dish per meal and day, as the app pre-selects.
	init_selection() {
		const o = this.o;
		this.days = [...new Set(o.delivery_dates.map((d) => d.date))].sort();
		this.day = this.day && this.days.includes(this.day) ? this.day : this.days[0];
		this.sel = o.items
			.filter((i) => i.item_code !== SWB_NOT_SELECTED)
			.map((i) => ({
				delivery_date: i.delivery_date,
				meal: i.meal || "",
				item_code: i.item_code,
				qty: i.qty || 1,
				note: i.note || "",
				is_extra: i.is_extra,
				extra_portion: i.extra_portion,
			}));
		this.prefilled = false;
		if (!this.sel.length) {
			for (const day of this.days) {
				for (const meal of o.meals) {
					const first = ((this.opts.dates[day] || {})[meal] || []).find((x) => x.default);
					if (first) this.sel.push({ delivery_date: day, meal, item_code: first.item_code, qty: 1, note: "", is_extra: 0, extra_portion: 0 });
				}
			}
			this.prefilled = this.sel.length > 0;
		}
		this.dirty = this.prefilled;
	}

	// The app's pick-dishes check: the first week must be complete; a later day left
	// short is dropped on save and stays for the customer to pick.
	dish_issues() {
		const blocking = [];
		const later = new Set();
		for (const day of this.days) {
			for (const meal of this.o.meals) {
				const lim = this.opts.limits[meal] || { min: 0, max: null };
				const n = this.sel.filter((r) => r.delivery_date === day && r.meal === meal && !r.is_extra).length;
				if (lim.max !== null && n > lim.max) blocking.push(__("{0}: {1} allows up to {2}. Selected {3}.", [this.date(day), meal, lim.max, n]));
				else if (n < lim.min) {
					if (day < this.opts.first_week_end) blocking.push(__("{0}: {1} requires at least {2}. Selected {3}.", [this.date(day), meal, lim.min, n]));
					else later.add(day);
				}
			}
		}
		return { blocking, later: [...later] };
	}

	day_state(day) {
		const short = this.o.meals.some((meal) => {
			const lim = this.opts.limits[meal] || { min: 0 };
			return this.sel.filter((r) => r.delivery_date === day && r.meal === meal && !r.is_extra).length < lim.min;
		});
		return short ? "missing" : "ok";
	}

	render_picker() {
		const esc = frappe.utils.escape_html;
		const $p = this.$("dishes").find('[data-role="picker"]');
		const day = this.day;
		const menu = this.opts.dates[day] || {};
		const issues = this.dish_issues();
		const no_menu = !Object.values(menu).some((list) => list.length);

		const meal_block = (meal) => {
			const lim = this.opts.limits[meal] || { min: 0, max: null };
			const rows = this.sel.map((r, i) => ({ ...r, i })).filter((r) => r.delivery_date === day && r.meal === meal);
			const base = rows.filter((r) => !r.is_extra).length;
			const rule = lim.max === null ? __("at least {0}", [lim.min]) : lim.min === lim.max ? __("exactly {0}", [lim.min]) : __("{0} to {1}", [lim.min, lim.max]);
			return `<div class="swb-meal">
				<div class="swb-meal-head"><b>${esc(meal)}</b><span class="${base < lim.min ? "swb-warn" : "swb-muted"}">${__("{0} selected · {1}", [base, rule])}</span></div>
				${rows.map((r) => this.dish_row(r)).join("")}
				<div class="swb-chips">${(menu[meal] || [])
					.map(
						(x) => `<span class="swb-chip" data-add="${esc(x.item_code)}" data-meal="${esc(meal)}">${frappe.utils.icon("add", "xs")} ${esc(x.item_name)}${
							x.default ? ` <small>${__("default")}</small>` : ""
						}</span>`
					)
					.join("") || `<span class="swb-muted">${__("No menu published for this meal on this day.")}</span>`}</div>
			</div>`;
		};
		const addon_rows = this.sel.map((r, i) => ({ ...r, i })).filter((r) => r.delivery_date === day && !r.meal);

		$p.html(`
			${this.prefilled ? `<div class="swb-note">${__("Default dishes were pre-selected for every meal, as the app does. Change them as the customer wants, then save.")}</div>` : ""}
			<div class="swb-days-scroll">${this.days
				.map(
					(d) => `<button class="swb-daybtn ${d === day ? "active" : ""} ${this.day_state(d)}" data-day="${d}">
						<small>${__(moment(d).format("ddd"))}</small><b>${moment(d).format("D MMM")}</b>${d < this.opts.first_week_end ? `<i>${__("week 1")}</i>` : ""}
					</button>`
				)
				.join("")}</div>
			${no_menu ? `<div class="swb-blockers">${__("No published menu for {0}. Publish the Dish Schedule for this date first.", [this.date(day)])}</div>` : ""}
			${this.o.meals.map(meal_block).join("")}
			<div class="swb-meal">
				<div class="swb-meal-head"><b>${__("Add-ons")}</b><span class="swb-muted">${__("optional, charged separately")}</span></div>
				${addon_rows.map((r) => this.dish_row(r)).join("")}
				<div class="swb-addon-add">
					<select class="form-control input-sm" data-role="addon">${[`<option value="">${__("Choose an add-on…")}</option>`]
						.concat(this.opts.addons.map((a) => `<option value="${esc(a.item_code)}">${esc(a.item_name)} (+${this.fmt(a.rate)})</option>`))
						.join("")}</select>
					<button class="btn btn-default btn-sm" data-role="add-addon">${__("Add")}</button>
				</div>
			</div>
			${issues.blocking.length ? `<ul class="swb-blockers">${issues.blocking.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>` : ""}
			${
				issues.later.length
					? `<div class="swb-note">${esc(
							__("Not complete, left for the customer to pick in the app: {0}.", [issues.later.map((d) => this.date(d)).join(", ")])
					  )}</div>`
					: ""
			}
			<div class="swb-ws-foot">
				<span class="swb-muted">${this.dirty ? __("Unsaved changes") : __("Saved")}</span>
				<button class="btn btn-primary btn-sm" data-role="save-dishes" ${issues.blocking.length || !this.dirty ? "disabled" : ""}>${__("Save dishes")}</button>
			</div>`);

		$p.find("[data-day]").on("click", (e) => {
			this.day = $(e.currentTarget).data("day");
			this.render_picker();
		});
		$p.find("[data-add]").on("click", (e) => this.add_dish($(e.currentTarget).data("meal"), $(e.currentTarget).data("add")));
		$p.find('[data-role="add-addon"]').on("click", () => {
			const code = $p.find('[data-role="addon"]').val();
			if (!code) return;
			this.sel.push({ delivery_date: day, meal: "", item_code: code, qty: 1, note: "", is_extra: 0, extra_portion: 0 });
			this.changed();
		});
		$p.find("[data-remove]").on("click", (e) => {
			this.sel.splice(cint($(e.currentTarget).data("remove")), 1);
			this.changed();
		});
		$p.find("[data-qty]").on("change", (e) => {
			const v = Math.min(Math.max(cint($(e.currentTarget).val()), 1), 100);
			this.sel[cint($(e.currentTarget).data("qty"))].qty = v;
			this.changed();
		});
		$p.find("[data-note]").on("change", (e) => {
			this.sel[cint($(e.currentTarget).data("note"))].note = $(e.currentTarget).val();
			this.dirty = true;
		});
		$p.find("[data-calories]").on("change", (e) => {
			this.sel[cint($(e.currentTarget).data("calories"))].extra_portion = e.currentTarget.checked ? 1 : 0;
			this.changed();
		});
		$p.find('[data-role="save-dishes"]').on("click", () => this.save_dishes());
	}

	dish_row(r) {
		const esc = frappe.utils.escape_html;
		return `<div class="swb-dish">
			<div class="swb-dish-name">${esc(this.item_name(r.delivery_date, r.meal, r.item_code))}${
				r.is_extra ? ` <span class="swb-tag">${__("Extra, charged · not in calories")}</span>` : ""
			}</div>
			<input type="number" min="1" max="100" class="form-control input-xs" data-qty="${r.i}" value="${r.qty}" title="${__("Quantity")}">
			<input type="text" class="form-control input-xs" data-note="${r.i}" value="${esc(r.note || "")}" placeholder="${__("Note")}">
			${
				r.meal
					? ""
					: `<label class="swb-small" title="${__("Don't add this add-on to the calorie count")}"><input type="checkbox" data-calories="${r.i}" ${r.extra_portion ? "checked" : ""}> ${__("not in calories")}</label>`
			}
			<a class="swb-muted" data-remove="${r.i}">${__("Remove")}</a>
		</div>`;
	}

	changed() {
		this.dirty = true;
		this.render_picker();
	}

	// Over the meal's max the app asks: add as an extra (charged, not in calories) or replace a dish.
	add_dish(meal, code) {
		const day = this.day;
		const lim = this.opts.limits[meal] || { max: null };
		const base = this.sel.map((r, i) => ({ ...r, i })).filter((r) => r.delivery_date === day && r.meal === meal && !r.is_extra);
		const row = { delivery_date: day, meal, item_code: code, qty: 1, note: "", is_extra: 0, extra_portion: 0 };
		if (lim.max === null || base.length < lim.max) {
			this.sel.push(row);
			return this.changed();
		}
		const d = new frappe.ui.Dialog({
			title: __("Meal limit reached"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${__("{0} allows up to {1} a day. Add this dish as an extra for an additional charge (it won't count toward calories), or replace one of the chosen dishes.", [frappe.utils.escape_html(meal), lim.max])}</p>`,
				},
				{
					fieldtype: "Select",
					fieldname: "replace",
					label: __("Dish to replace"),
					options: base.map((r) => ({ label: this.item_name(day, meal, r.item_code), value: String(r.i) })),
				},
			],
			primary_action_label: __("Replace"),
			primary_action: (v) => {
				if (!v.replace) return;
				this.sel[cint(v.replace)].item_code = code;
				d.hide();
				this.changed();
			},
			secondary_action_label: __("Add as extra"),
			secondary_action: () => {
				this.sel.push({ ...row, is_extra: 1 });
				d.hide();
				this.changed();
			},
		});
		d.show();
	}

	save_dishes() {
		this.call("save_dishes", { items: this.sel }, __("Saving dishes…")).then((r) => {
			if (r && r.left_for_customer && r.left_for_customer.length) {
				frappe.show_alert({ message: __("Saved. {0} day(s) left for the customer to pick.", [r.left_for_customer.length]), indicator: "orange" });
			} else {
				frappe.show_alert({ message: __("Dishes saved"), indicator: "green" });
			}
			this.load();
		});
	}

	// ---------- customer profile (the app's checkout contact step) ----------

	render_profile() {
		const p = this.o.profile;
		const $s = this.$("profile");
		$s.html(`<div data-role="pf"></div>
			${p.missing.length ? `<ul class="swb-blockers">${p.missing.map((m) => `<li>${frappe.utils.escape_html(m)}</li>`).join("")}</ul>` : ""}
			<div class="swb-ws-foot"><span class="swb-muted">${__("Saved to the customer, and to their app account when they have one.")}</span>
			<button class="btn btn-primary btn-sm" data-role="save-profile">${__("Save profile")}</button></div>`);
		const fg = new frappe.ui.FieldGroup({
			body: $s.find('[data-role="pf"]'),
			fields: [
				{ fieldtype: "Data", fieldname: "full_name", label: __("Full Name"), reqd: 1, default: p.full_name },
				{ fieldtype: "Select", fieldname: "gender", label: __("Gender"), reqd: 1, options: ["", "Male", "Female"], default: p.gender || "" },
				{ fieldtype: "Date", fieldname: "birth_date", label: __("Date of Birth"), reqd: 1, default: p.birth_date, max_date: new Date() },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "phone", label: __("Phone"), reqd: 1, default: p.phone, description: __("8 digits") },
				{ fieldtype: "Data", fieldname: "hear_about_us", label: __("How did you hear about us?"), reqd: 1, default: p.hear_about_us },
				{ fieldtype: "Data", fieldname: "referred_by", label: __("Referred by"), default: p.referred_by },
			],
		});
		fg.make();
		const phone = fg.get_field("phone");
		phone.$input
			.attr({ inputmode: "numeric", placeholder: "5555 1234" })
			.wrap('<div class="swb-phone"></div>')
			.before(`<span>+${SWB_COUNTRY_CODE}</span>`)
			.on("input", () => {
				const local = swb_local_mobile(phone.$input.val()).slice(0, 8);
				if (phone.$input.val() !== local) phone.$input.val(local);
			});
		$s.find('[data-role="save-profile"]').on("click", () => {
			const values = fg.get_values(true) || {};
			values.phone = swb_local_mobile(phone.$input.val());
			this.call("save_profile", { data: values }, __("Saving profile…")).then(() => {
				frappe.show_alert({ message: __("Profile saved"), indicator: "green" });
				this.load();
			});
		});
	}

	// ---------- review and voucher ----------

	render_review() {
		const o = this.o;
		const t = o.totals;
		const esc = frappe.utils.escape_html;
		const row = (label, value, strong) => `<div class="swb-row ${strong ? "swb-total" : ""}"><span>${label}</span><span>${value}</span></div>`;
		const lines = {};
		for (const i of o.items) {
			const key = i.meal ? `${i.meal}${i.is_extra ? ` (${__("extra")})` : ""}` : __("Add-ons");
			lines[key] = lines[key] || { qty: 0, amount: 0 };
			lines[key].qty += i.qty;
			lines[key].amount += i.amount;
		}
		const $s = this.$("review");
		$s.html(`
			<table class="swb-lines"><thead><tr><th>${__("Item")}</th><th>${__("Qty")}</th><th>${__("Amount")}</th></tr></thead>
			<tbody>${Object.entries(lines)
				.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v.qty}</td><td>${this.fmt(v.amount)}</td></tr>`)
				.join("")}</tbody></table>
			${row(__("Subtotal"), this.fmt(t.total))}
			${row(__("Delivery Fee"), __("FREE"))}
			${t.total_taxes_and_charges ? row(__("Service Fee"), this.fmt(t.total_taxes_and_charges)) : ""}
			${t.additional_discount_percentage ? row(__("Discount %"), `${t.additional_discount_percentage}%`) : ""}
			${t.discount_amount ? row(__("Discount"), `− ${this.fmt(t.discount_amount)}`) : ""}
			${row(__("Total"), this.fmt(t.grand_total))}
			${row(__("Amount to pay"), this.fmt(t.rounded_total), true)}
			<div class="swb-voucher">${
				o.coupon_code
					? `<span>${__("Voucher applied")}: <b>${esc(o.coupon_code)}</b></span><button class="btn btn-default btn-sm" data-role="remove-voucher">${__("Remove")}</button>`
					: `<input type="text" class="form-control input-sm" data-role="voucher" placeholder="${__("Voucher code")}"><button class="btn btn-default btn-sm" data-role="apply-voucher">${__("Apply Code")}</button>`
			}</div>`);
		$s.find('[data-role="apply-voucher"]').on("click", () => {
			const code = ($s.find('[data-role="voucher"]').val() || "").trim();
			if (!code) return frappe.show_alert({ message: __("Enter Voucher Code"), indicator: "orange" });
			this.call("apply_voucher", { voucher_code: code }, __("Applying voucher…")).then((d) => {
				frappe.show_alert({ message: __("Voucher applied"), indicator: "green" });
				this.o = d;
				this.render();
			});
		});
		$s.find('[data-role="remove-voucher"]').on("click", () =>
			this.call("remove_voucher", {}, __("Removing voucher…")).then((d) => ((this.o = d), this.render()))
		);
	}

	// ---------- payment ----------

	render_payment() {
		const o = this.o;
		const esc = frappe.utils.escape_html;
		const $s = this.$("payment");
		if (o.payment_blockers.length) {
			return $s.html(`<p class="swb-muted">${__("Before the customer can pay:")}</p>
				<ul class="swb-blockers">${o.payment_blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>`);
		}
		$s.html(`
			<div class="swb-pay">
				<div class="swb-pay-opt">
					<h5>${__("Send a payment link")}</h5>
					<p class="swb-muted">${__("The customer pays {0} by card on SkipCash, no app needed. The subscription becomes active within a few minutes of payment.", [this.fmt(o.totals.rounded_total)])}</p>
					<div class="swb-link"><input type="text" readonly value="${esc(o.payment_link)}" data-role="pay-url">
						<button class="btn btn-default btn-sm" data-role="copy-pay">${frappe.utils.icon("link-url", "sm")} ${__("Copy link")}</button></div>
					<button class="btn btn-default btn-sm" data-role="check-pay">${__("Check payment")}</button>
				</div>
				<div class="swb-pay-opt">
					<h5>${__("Record a cash payment")}</h5>
					<p class="swb-muted">${__("The customer paid {0} in cash. The subscription is confirmed now and the payment booked.", [this.fmt(o.totals.rounded_total)])}</p>
					<label class="swb-small"><input type="checkbox" data-role="terms"> ${__("The customer agrees to the Privacy Policy and Terms of Use")}</label>
					<button class="btn btn-primary btn-sm" data-role="cash" disabled>${__("Record cash payment")}</button>
				</div>
			</div>`);
		$s.find('[data-role="pay-url"]').on("focus", (e) => e.currentTarget.select());
		$s.find('[data-role="copy-pay"]').on("click", () => frappe.utils.copy_to_clipboard(o.payment_link));
		$s.find('[data-role="check-pay"]').on("click", () =>
			this.call("check_link_payment", {}, __("Checking payment…")).then((r) => {
				if (r.paid) {
					frappe.show_alert({ message: __("Payment received; the subscription is confirmed."), indicator: "green" });
					this.load();
				} else {
					frappe.msgprint(__("No payment has been received for this subscription yet."));
				}
			})
		);
		$s.find('[data-role="terms"]').on("change", (e) => $s.find('[data-role="cash"]').prop("disabled", !e.currentTarget.checked));
		$s.find('[data-role="cash"]').on("click", () =>
			frappe.confirm(__("Record a cash payment of {0} and confirm {1}?", [this.fmt(o.totals.rounded_total), esc(o.name)]), () =>
				this.call("record_cash_payment", { terms_accepted: 1 }, __("Recording payment…")).then((d) => {
					frappe.show_alert({ message: __("Payment recorded; the subscription is confirmed."), indicator: "green" });
					this.o = d;
					this.render();
				})
			)
		);
	}

	// ---------- paid subscription ----------

	render_overview() {
		const o = this.o;
		const esc = frappe.utils.escape_html;
		const row = (label, value) => `<div class="swb-row"><span>${label}</span><span>${value || "—"}</span></div>`;
		const delivered = o.delivery_dates.filter((d) => d.status !== "Pending" && d.status !== "Paused").length;
		this.$("overview").html(`
			${row(__("Meals"), esc(o.meals.join(", ")))}
			${row(__("Meal choice"), esc(o.meal_choice || ""))}
			${row(__("Deliveries"), __("{0} of {1} done", [delivered, o.delivery_dates.length]))}
			${row(__("Addresses"), esc(o.addresses.map((a) => a.title).join(", ")))}
			${row(__("Allergens"), esc(o.allergens.join(", ")))}
			${row(__("Paid"), o.payments.map((p) => `${this.fmt(p.amount)} · ${esc(p.mode_of_payment || "")} · ${this.date(p.posting_date)}`).join("<br>") || __("Not recorded"))}
			${o.renewal_of ? row(__("Renewal of"), `<a data-open="${esc(o.renewal_of)}">${esc(o.renewal_of)}</a>`) : ""}`);
		this.$("overview").find("[data-open]").on("click", (e) => this.d.open_order($(e.currentTarget).data("open")));
	}

	render_pause() {
		const o = this.o;
		const m = o.manage;
		const $s = this.$("pause");
		if (o.subscription_status === "Paused") {
			$s.html(`<p>${__("Paused from {0} to {1}.", [this.date(o.pause_start_date), this.date(o.pause_end_date)])}</p>
				<button class="btn btn-primary btn-sm" data-role="resume">${__("Resume subscription")}</button>`);
			return $s.find('[data-role="resume"]').on("click", () =>
				frappe.confirm(__("Resume this subscription now?"), () =>
					this.call("resume", {}, __("Resuming…")).then((d) => {
						frappe.show_alert({ message: __("Subscription resumed successfully"), indicator: "green" });
						this.o = d;
						this.render();
					})
				)
			);
		}
		if (!m.pause_enabled) return $s.html(`<div class="swb-muted">${__("Pausing is turned off in App Settings.")}</div>`);
		if (o.subscription_status !== "Active") return $s.html(`<div class="swb-muted">${__("Only an active subscription can be paused.")}</div>`);
		if (!m.pauses_left) {
			return $s.html(`<div class="swb-muted">${__("Pause unavailable: this subscription has used its {0} pause(s).", [m.max_pause])}</div>`);
		}
		$s.html(`<p class="swb-muted">${__("Remaining pauses: {0} of {1}. Paused deliveries move to the end of the subscription.", [m.pauses_left, m.max_pause])}</p>
			<div class="swb-pause">
				<label>${__("From")}<input type="date" class="form-control input-sm" data-role="p-start" min="${m.pause_from}" max="${m.pause_until}"></label>
				<label>${__("To")}<input type="date" class="form-control input-sm" data-role="p-end" min="${m.pause_from}" max="${m.pause_end_until}"></label>
				<button class="btn btn-primary btn-sm" data-role="pause">${__("Pause subscription")}</button>
			</div>`);
		$s.find('[data-role="pause"]').on("click", () => {
			const start = $s.find('[data-role="p-start"]').val();
			const end = $s.find('[data-role="p-end"]').val();
			if (!start) return frappe.msgprint(__("Start date is required."));
			if (!end) return frappe.msgprint(__("End date is required."));
			if (end <= start) return frappe.msgprint(__("End date must be after start date."));
			this.call("pause", { start_date: start, end_date: end }, __("Pausing…")).then((d) => {
				frappe.show_alert({ message: __("Paused successfully"), indicator: "green" });
				this.o = d;
				this.render();
			});
		});
	}

	render_renew() {
		const m = this.o.manage;
		const esc = frappe.utils.escape_html;
		const $s = this.$("renew");
		if (m.draft_renewal) {
			$s.html(`<p>${__("A renewal is being prepared: {0}.", [esc(m.draft_renewal)])}</p><button class="btn btn-primary btn-sm" data-open="${esc(m.draft_renewal)}">${__("Continue renewal")}</button>`);
		} else if (m.upcoming_renewal) {
			$s.html(`<p>${__("Renewal scheduled: {0}.", [esc(m.upcoming_renewal)])}</p><button class="btn btn-default btn-sm" data-open="${esc(m.upcoming_renewal)}">${__("Open renewal")}</button>`);
		} else if (m.renew_blockers.length) {
			$s.html(`<ul class="swb-blockers">${m.renew_blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>`);
		} else {
			$s.html(`<p class="swb-muted">${__("Same plan, meals and delivery days, starting after this one ends. Dishes are picked for the new dates.")}</p>
				<button class="btn btn-primary btn-sm" data-role="renew">${__("Renew now")}</button>`);
		}
		$s.find("[data-open]").on("click", (e) => this.d.open_order($(e.currentTarget).data("open")));
		$s.find('[data-role="renew"]').on("click", () =>
			this.call("renew", {}, __("Creating the renewal…")).then((r) => {
				const open = () => this.d.open_order(r.name);
				r.has_gap
					? frappe.msgprint({
							title: __("Heads up — delivery gap"),
							message: __("The first delivery will be {0}. There will be a {1}-day gap with no deliveries.", [this.date(r.start_date), r.gap_days]),
							primary_action: { label: __("Continue"), action: open },
					  })
					: open();
			})
		);
	}

	// The app's Edit Items: same date and meal, nothing inside the buffer window.
	render_swap() {
		const o = this.o;
		const $s = this.$("swap");
		if (o.manage.my_way) return $s.html(`<div class="swb-muted">${__("Editing a MY WAY plan is not available yet.")}</div>`);
		$s.html(`<div class="swb-muted">${__("Loading the menu…")}</div>`);
		this.call("get_dish_options").then((opts) => {
			this.opts = opts;
			this.days = [...new Set(o.delivery_dates.map((d) => d.date))].sort();
			this.day = this.days.find((d) => d >= opts.edit_from) || this.days[0];
			this.swaps = {};
			this.render_swap_day();
		});
	}

	render_swap_day() {
		const o = this.o;
		const esc = frappe.utils.escape_html;
		const $s = this.$("swap");
		const day = this.day;
		const locked = day < this.opts.edit_from;
		const rows = o.items.filter((i) => i.delivery_date === day);
		const options = (i) => (i.meal ? ((this.opts.dates[day] || {})[i.meal] || []) : this.opts.addons);
		$s.html(`
			<p class="swb-muted">${__("Dishes can be changed from {0}; earlier days are within the kitchen buffer.", [this.date(this.opts.edit_from)])}</p>
			<div class="swb-days-scroll">${this.days
				.map((d) => `<button class="swb-daybtn ${d === day ? "active" : ""} ${d < this.opts.edit_from ? "locked" : ""}" data-day="${d}"><small>${__(moment(d).format("ddd"))}</small><b>${moment(d).format("D MMM")}</b></button>`)
				.join("")}</div>
			${
				rows.length
					? rows
							.map((i) => {
								const current = this.swaps[i.name] || i.item_code;
								const list = options(i);
								return `<div class="swb-swap"><div class="swb-dish-name"><b>${esc(i.meal || __("Add-on"))}</b></div>
									<select class="form-control input-sm" data-swap="${esc(i.name)}" ${locked ? "disabled" : ""}>
										${i.item_code === SWB_NOT_SELECTED ? `<option value="${SWB_NOT_SELECTED}">${__("Not selected yet")}</option>` : ""}
										${list
											.map((x) => `<option value="${esc(x.item_code)}" ${x.item_code === current ? "selected" : ""}>${esc(x.item_name)}</option>`)
											.join("")}
										${list.some((x) => x.item_code === i.item_code) || i.item_code === SWB_NOT_SELECTED ? "" : `<option value="${esc(i.item_code)}" selected>${esc(i.item_name)}</option>`}
									</select></div>`;
							})
							.join("")
					: `<div class="swb-muted">${__("No dishes on this day.")}</div>`
			}
			${locked ? `<div class="swb-note">${__("Changes within the buffer window can't be edited.")}</div>` : ""}
			<div class="swb-ws-foot"><span class="swb-muted">${__("{0} change(s)", [Object.keys(this.swaps).length])}</span>
				<button class="btn btn-primary btn-sm" data-role="save-swaps" ${Object.keys(this.swaps).length ? "" : "disabled"}>${__("Save changes")}</button></div>`);
		$s.find("[data-day]").on("click", (e) => {
			this.day = $(e.currentTarget).data("day");
			this.render_swap_day();
		});
		$s.find("[data-swap]").on("change", (e) => {
			const name = $(e.currentTarget).data("swap");
			const value = $(e.currentTarget).val();
			const row = o.items.find((i) => i.name === name);
			if (value === row.item_code) delete this.swaps[name];
			else this.swaps[name] = value;
			this.render_swap_day();
		});
		$s.find('[data-role="save-swaps"]').on("click", () => {
			const changes = Object.entries(this.swaps).map(([name, item_code]) => ({ name, item_code }));
			this.call("replace_dishes", { changes }, __("Saving changes…")).then(() => {
				frappe.show_alert({ message: __("Dishes changed"), indicator: "green" });
				this.load();
			});
		});
	}
}

function swb_status_pill(o) {
	const status = o.docstatus === 0 ? "Draft" : o.subscription_status || "Active";
	const color = { Draft: "gray", Active: "green", Paused: "orange", Pending: "blue", Completed: "darkgrey", Cancelled: "red" }[status] || "gray";
	return `<span class="indicator-pill ${color}">${__(status)}</span>`;
}

const SWB_CSS = `
.swb { display:grid; grid-template-columns:minmax(0,1fr) 360px; gap:16px; align-items:start; padding-bottom:40px; }
.swb-main { display:flex; flex-direction:column; gap:16px; min-width:0; }
.swb-side { position:sticky; top:calc(var(--navbar-height, 48px) + 16px); }
.swb-card { background:var(--card-bg); border:1px solid var(--border-color); border-radius:var(--border-radius-lg, 12px); }
.swb-card-head { display:flex; align-items:center; gap:10px; padding:12px 16px; border-bottom:1px solid var(--border-color); font-weight:600; font-size:var(--text-md, 14px); }
.swb-card-body { padding:16px; }
.swb-step { width:24px; height:24px; border-radius:50%; display:inline-flex; align-items:center; justify-content:center; background:var(--primary); color:var(--white, #fff); font-size:12px; }
.swb-toggle { display:inline-flex; padding:3px; margin-bottom:12px; border-radius:8px; background:var(--control-bg); }
.swb-toggle button { border:0; background:transparent; padding:5px 14px; border-radius:6px; font-size:var(--text-sm, 13px); color:var(--text-muted); }
.swb-toggle button.active { background:var(--card-bg); color:var(--text-color); box-shadow:var(--shadow-sm); font-weight:500; }
.swb-label { font-size:var(--text-sm, 13px); color:var(--text-muted); margin:4px 0 8px; }
.swb-chips { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; }
.swb-chip { display:inline-flex; align-items:center; gap:6px; padding:5px 12px; border-radius:999px; border:1px solid var(--border-color); cursor:pointer; user-select:none; font-size:var(--text-sm, 13px); }
.swb-chip small { color:var(--text-muted); }
.swb-chip.on { border-color:var(--primary); background:var(--bg-blue, rgba(59,130,246,.1)); color:var(--text-color); }
.swb-chip.locked { cursor:default; }
.swb-hint, .swb-muted { color:var(--text-muted); font-size:var(--text-sm, 13px); }
.swb-small { font-size:var(--text-xs, 11px); margin-top:8px; }
.swb-strong { font-weight:600; }
.swb-profile { display:flex; align-items:center; gap:12px; padding:10px 12px; border-radius:8px; background:var(--control-bg); }
.swb-profile > div:nth-child(2) { flex:1; min-width:0; }
.swb-avatar { width:36px; height:36px; border-radius:50%; display:flex; align-items:center; justify-content:center; background:var(--primary); color:var(--white, #fff); font-weight:600; }
.swb-days { display:grid; grid-template-columns:repeat(7, minmax(0,1fr)); gap:6px; margin-bottom:14px; }
.swb-day { border-radius:8px; padding:6px 4px; text-align:center; border:1px solid var(--border-color); display:flex; flex-direction:column; min-width:0; }
.swb-day small { font-size:10px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--text-muted); }
.swb-day.ok { background:var(--bg-green); border-color:var(--green-300, #86efac); }
.swb-day.missing { background:var(--bg-red); border-color:var(--red-300, #fca5a5); }
.swb-day.clash { background:var(--bg-orange); border-color:var(--orange-300, #fdba74); }
.swb-day.off { opacity:.55; }
.swb-addresses { display:grid; grid-template-columns:repeat(auto-fill, minmax(240px, 1fr)); gap:10px; margin-bottom:12px; }
.swb-address { display:flex; gap:10px; align-items:flex-start; padding:12px; border:1px solid var(--border-color); border-radius:10px; margin:0; cursor:pointer; font-weight:normal; }
.swb-address.on { border-color:var(--primary); }
.swb-address-body { flex:1; min-width:0; }
.swb-address-actions { display:flex; gap:12px; margin-top:8px; font-size:var(--text-sm, 13px); }
.swb-tag { font-size:10px; font-weight:500; padding:1px 6px; border-radius:4px; background:var(--bg-blue); color:var(--text-color); vertical-align:middle; }
.swb-mini-days { display:flex; gap:4px; margin-top:8px; }
.swb-mini-days span { font-size:10px; line-height:18px; width:24px; text-align:center; border-radius:4px; background:var(--control-bg); color:var(--text-light, var(--text-muted)); }
.swb-mini-days span.on { background:var(--bg-green); color:var(--text-color); font-weight:600; }
.swb-row { display:flex; justify-content:space-between; gap:12px; padding:5px 0; font-size:var(--text-sm, 13px); }
.swb-row span:first-child { color:var(--text-muted); }
.swb-row span:last-child { text-align:right; font-weight:500; overflow-wrap:anywhere; }
.swb-lines { width:100%; margin-top:10px; font-size:var(--text-sm, 13px); }
.swb-lines th { color:var(--text-muted); font-weight:500; border-bottom:1px solid var(--border-color); padding:4px 0; }
.swb-lines td { padding:4px 0; }
.swb-lines th:not(:first-child), .swb-lines td:not(:first-child) { text-align:right; }
.swb-total { display:flex; justify-content:space-between; border-top:1px solid var(--border-color); margin-top:6px; padding-top:8px; font-weight:600; font-size:var(--text-md, 14px); }
.swb-blockers { margin:12px 0; padding:10px 10px 10px 28px; border-radius:8px; background:var(--bg-orange); font-size:var(--text-sm, 13px); }
.swb-summary .btn-block { margin-top:12px; }
.swb-success { max-width:560px; margin:24px auto; padding:32px; text-align:center; }
.swb-success-icon { width:56px; height:56px; margin:0 auto 12px; border-radius:50%; display:flex; align-items:center; justify-content:center; background:var(--bg-green); color:var(--green-600, #16a34a); }
.swb-success-grid { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin:20px 0; text-align:left; }
.swb-success-grid div { padding:10px 12px; border-radius:8px; background:var(--control-bg); display:flex; flex-direction:column; }
.swb-success-grid small { color:var(--text-muted); }
.swb-phone { display:flex; align-items:stretch; }
.swb-phone > span { display:flex; align-items:center; padding:0 10px; border-radius:var(--border-radius, 6px) 0 0 var(--border-radius, 6px); background:var(--control-bg); border-right:1px solid var(--border-color); color:var(--text-muted); font-size:var(--text-sm, 13px); }
.swb-phone > input { border-top-left-radius:0; border-bottom-left-radius:0; }
.swb-link { display:flex; gap:8px; align-items:center; margin:0 0 16px; padding:6px 6px 6px 12px; border-radius:8px; background:var(--control-bg); }
.swb-link input { flex:1; min-width:0; border:0; background:transparent; color:var(--text-color); font-size:var(--text-sm, 13px); outline:none; }
.swb-success-actions { display:flex; gap:8px; justify-content:center; }
@media (max-width: 991px) {
	.swb { grid-template-columns:1fr; }
	.swb-side { position:static; }
	.swb-days small { display:none; }
}

.swb-nav { margin-bottom:12px; }
.swb-nav .swb-toggle { max-width:420px; }
.swb-find .swb-card-body > div + div { margin-top:12px; }
.swb-find-table td { vertical-align:middle; }
.swb-ws { display:flex; flex-direction:column; gap:16px; padding-bottom:40px; }
.swb-ws-head { margin-bottom:16px; }
.swb-ws-title { display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap; align-items:flex-start; }
.swb-ws-title h4 { margin:0 0 4px; display:flex; gap:8px; align-items:center; }
.swb-ws-actions { display:flex; gap:8px; flex-wrap:wrap; }
.swb-ws-foot { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:12px; }
.swb-days-scroll { display:flex; gap:6px; overflow-x:auto; padding-bottom:6px; margin:12px 0; }
.swb-daybtn { flex:0 0 auto; display:flex; flex-direction:column; align-items:center; min-width:64px; padding:6px 8px; border-radius:8px; border:1px solid var(--border-color); background:var(--control-bg); cursor:pointer; }
.swb-daybtn small { color:var(--text-muted); }
.swb-daybtn i { font-style:normal; font-size:10px; color:var(--text-muted); }
.swb-daybtn.missing { border-color:var(--orange-400, #f5a623); }
.swb-daybtn.ok { border-color:var(--green-400, #48bb78); }
.swb-daybtn.locked { opacity:.55; }
.swb-daybtn.active { background:var(--primary); color:var(--white, #fff); border-color:var(--primary); }
.swb-daybtn.active small, .swb-daybtn.active i { color:inherit; }
.swb-meal { border-top:1px solid var(--border-color); padding:10px 0; }
.swb-meal-head { display:flex; justify-content:space-between; gap:8px; margin-bottom:6px; }
.swb-warn { color:var(--orange-600, #c05621); }
.swb-dish { display:grid; grid-template-columns:minmax(0,1fr) 64px minmax(0,160px) auto auto; gap:8px; align-items:center; padding:4px 0; }
.swb-dish-name { min-width:0; }
.swb-swap { display:grid; grid-template-columns:140px minmax(0,1fr); gap:8px; align-items:center; padding:4px 0; }
.swb-addon-add { display:flex; gap:8px; margin-top:6px; }
.swb-note { margin:8px 0; padding:8px 10px; border-radius:8px; background:var(--bg-blue, #eef6ff); font-size:var(--text-sm, 13px); }
.swb-voucher { display:flex; gap:8px; align-items:center; margin-top:12px; }
.swb-voucher input { max-width:220px; }
.swb-pay { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
.swb-pay-opt { border:1px solid var(--border-color); border-radius:8px; padding:12px; display:flex; flex-direction:column; gap:8px; align-items:flex-start; }
.swb-pay-opt h5 { margin:0; }
.swb-pause { display:flex; gap:12px; align-items:flex-end; flex-wrap:wrap; }
.swb-pause label { display:flex; flex-direction:column; gap:4px; font-size:var(--text-sm, 13px); }
@media (max-width: 768px) { .swb-pay { grid-template-columns:1fr; } .swb-dish { grid-template-columns:1fr 64px; } }
`;
