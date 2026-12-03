"""Desk › QTT SEO Plan: the keyword architecture (owner, 3 Dec 2026) — one main search intent per page, the \"free\" words
as second keywords, \"Free\" in titles only where honest; adds /thoothukudi/. A copy of qtt-os/website/KEYWORDS.md and
apps8.SEO (the website reads these titles from Desk on every build)."""

import frappe

PAGES = {
	"/": ("free business management software",
		"all in one business software India, small business management software, billing HR CRM website in one app, QTT OS",
		"Free Business Management Software, Small Business | QTT OS",
		"Billing, HR, CRM, website, online store, WhatsApp and marketing in one app. Free to start; HR for 10 staff, a website and CRM stay free. One plan as you grow."),
	"/features/": ("QTT OS software features",
		"all in one business app features, business management software features",
		"QTT OS Features: Billing, HR, CRM, Website & WhatsApp",
		"Every QTT OS feature in one list: GST billing and POS, attendance and payroll, CRM, website, online store, WhatsApp AI, social posts and designs."),
	"/pricing/": ("business software pricing India",
		"free business software, billing software price, payroll software price, one plan for all apps",
		"Business Software Pricing India: Free to Start | QTT OS",
		"QTT OS pricing in rupees: every app is free to start with a free amount, then one plan for all 8 apps. See what is free, what the plan includes and top-ups."),
	"/hr-software/": ("HRMS software for small business",
		"free HRMS software India, free payroll software India, free attendance app for employees, attendance and payroll software in one app, employee attendance tracking app, salary calculation software",
		"Free HRMS Software for Small Business: Payroll | QTT OS",
		"HRMS software for small business, free for up to 10 staff: employee attendance app with GPS, leave, shifts, salary calculation, payroll and payslips."),
	"/billing-software/": ("GST billing software for small business",
		"free GST billing software for small business, GST invoice maker app, free GST billing software for mobile, mobile POS billing app, stock management and billing software, free ERP software for small business in India",
		"GST Billing Software for Small Business | QTT OS",
		"GST billing software for small business, free to start: GST invoice maker app on your mobile, POS billing with UPI, stock management, purchases and accounts."),
	"/website/": ("website builder for small business India",
		"free website for business, website for small business, business website and online store",
		"Free Website for Small Business in India | QTT OS",
		"A free business website for small business in India: pick a design, see it with your name and approve. QTT builds, hosts and looks after it; edit it in the app."),
	"/online-store/": ("online store builder India",
		"create online store India, business website and online store, online store for small business",
		"Online Store Builder India, Free to Start | QTT OS",
		"Create an online store in India, free to start: products, orders, stock and UPI payments in the app. QTT sets it up, hosts and secures it; 20 orders free."),
	"/whatsapp-chatbot/": ("WhatsApp chatbot for small business",
		"free WhatsApp chatbot, AI WhatsApp receptionist in Tamil, WhatsApp automation for small business, WhatsApp order management, WhatsApp chatbot AI",
		"WhatsApp Chatbot for Small Business, Free to Start | QTT OS",
		"An AI WhatsApp receptionist on your own number, in Tamil or your customers' language: answers, reminders and order questions, then hands over to your team."),
	"/social-media/": ("AI social media post maker",
		"free social media post maker, social media post generator, social media scheduler for small business",
		"AI Social Media Post Maker, Free to Start | QTT OS",
		"AI social media post maker for small business: posts written every week in your language, festival wishes and a scheduler. Nothing posts until you approve."),
	"/articles-newsletters/": ("AI blog and article writer",
		"AI article writer, blog writing AI, email newsletter for small business",
		"AI Blog & Article Writer and Newsletters | QTT OS",
		"AI blog and article writer for small business: articles and email newsletters drafted from your own business details, ready to check, approve and schedule."),
	"/crm-software/": ("CRM software for small business India",
		"free CRM software for small business, CRM for lead management, quotation software, sales CRM India, customer follow-up software",
		"Free CRM Software for Small Business in India | QTT OS",
		"Free CRM software for small business in India: website enquiries, lead management, customer follow-up reminders and GST quotations sent on WhatsApp."),
	"/poster-maker/": ("AI poster maker online",
		"free poster maker online, logo maker, flyer maker, poster maker app",
		"AI Poster Maker Online: Posters, Logos & Flyers | QTT OS",
		"AI poster maker online for business: posters, flyers, logos and menus in your colours, changed by asking. Ready designs stay free; 10 AI designs free to start."),
	"/industries/food-and-drink/": ("POS billing software for restaurants",
		"restaurant billing software, bakery POS billing software, billing software for bakery, grocery shop billing",
		"POS Billing Software for Restaurants & Bakeries | QTT OS",
		"POS billing software for restaurants, bakeries and grocery shops: UPI and GST bills at the counter, ingredient stock, WhatsApp orders and festival posts."),
	"/industries/shops-and-retail/": ("retail shop billing software",
		"textile shop billing software, jewellery shop billing software, retail inventory management software, barcode billing",
		"Retail Shop Billing Software with Stock | QTT OS",
		"Retail shop billing software for textile, jewellery and general stores: barcode billing, stock across branches, GST reports, an online store and WhatsApp."),
	"/industries/small-business/": ("small business management software",
		"free ERP software for small business in India, business software for small business",
		"Small Business Management Software India | QTT OS",
		"Small business management software for India: billing, stock, HR and payroll, CRM, website and WhatsApp in one app. Free to start, then one plan."),
	"/industries/beauty-and-health/": ("salon management software",
		"spa software, clinic software, salon booking on WhatsApp",
		"Salon Management Software with WhatsApp | QTT OS",
		"Salon management software for salons, spas and clinics: booking questions answered on WhatsApp, staff attendance and payroll, and posts in your brand."),
	"/business-suite/": ("business website and WhatsApp management",
		"website, online store and WhatsApp set up for you, social media management",
		"Business Website & WhatsApp Management, Set Up Free | QTT OS",
		"QTT sets up and looks after your business website, online store, WhatsApp AI receptionist and social posts at no cost; you run them all from one app."),
	"/tamil-nadu/": ("billing software in Tamil Nadu",
		"business software Tamil Nadu, billing software Tirunelveli, HR software Chennai, Tamil billing app",
		"Billing Software in Tamil Nadu, in Tamil | QTT OS",
		"GST billing, POS, HR and payroll, CRM, website and WhatsApp chatbot for businesses across Tamil Nadu, made in Thoothukudi. Use it in Tamil. Free to start."),
	"/thoothukudi/": ("billing software in Thoothukudi",
		"website development in Thoothukudi, HR software Thoothukudi, business software Thoothukudi, Tuticorin, Tirunelveli",
		"Billing Software & Websites in Thoothukudi | QTT OS",
		"QTT OS is made in Thoothukudi: GST billing, HR and payroll, websites and WhatsApp for local businesses. Visit our W.G.C Road office or call us in Tamil."),
}
ARTICLES = '# The first 12 articles — briefs (3 Dec 2026)\n\nFor the Content Hub (the QTT business in QTT OS → website articles → queentouchtech.in/articles/). Each becomes a **draft**\nfor the owner to check and approve — nothing publishes by itself. Rules: only what QTT OS really does; no invented numbers,\ncustomers, reviews or comparisons; one H1 (the title), H2 sections, steps where it helps; screenshots from the app where\npossible; end with "Start free". The website adds the links to the product pages by itself (articles.TOPICS).\n\n1. **How to Create a GST Invoice on Your Mobile Phone** → /billing-software/\n   Meta: Make a GST invoice on your phone in a few steps: add your items with GST rate and HSN, pick the customer and share the bill as a PDF on WhatsApp.\n   H2: What a GST invoice must show · Set up your business and GST number once · Add items with GST rate and HSN · Make the invoice, step by step · Share it on WhatsApp or print · Where GST reports come from\n\n2. **Attendance and Payroll Software for a Small Business: What to Set Up First** → /hr-software/\n   Meta: Attendance, leave and payroll for a small team in one app: the order to set it up, from adding staff to the first payslip. Free for up to 10 staff.\n   H2: Add your people (or import from Excel) · Office location and GPS check-in · Shifts and attendance rules · Leave and holidays · Salary templates and the first payroll · Payslips your staff can open\n\n3. **How to Manage Shop Billing, Stock and Purchases in One App** → /billing-software/\n   Meta: Billing, stock and supplier bills in one place: how sales take stock out, purchases bring it in, and what you owe and profit stay right.\n   H2: Why separate books go wrong · Items with price, cost and low-stock level · Billing takes stock out · Supplier bills bring stock in · Who owes you, whom you owe · Profit and GST at month end\n\n4. **How to Set Up WhatsApp Automation for a Small Business** → /whatsapp-chatbot/\n   Meta: Set up WhatsApp automation step by step: your own number, an AI receptionist that answers in your customers\' language, reminders and your daily report.\n   H2: What to automate first · Connect your own number · Teach the receptionist your business · When it hands over to your team · Reminders and the daily report · Broadcasts without spamming\n\n5. **How to Build a Business Website Without Hiring a Developer** → /website/\n   Meta: Get a business website without a developer: choose a design, see it with your name, approve it and change words and photos yourself from your phone.\n   H2: What a small business website needs · Pick a design for your kind of business · See it with your name before it goes live · Your domain · Enquiry form and WhatsApp button · Keep it fresh with articles\n\n6. **How to Start an Online Store in Tamil Nadu** → /online-store/\n   Meta: Start an online store in Tamil Nadu: products and photos, UPI payments, delivery and returns, and orders you run from one app on your phone.\n   H2: Decide what you sell online · Products, photos and stock · Payments by UPI and card · Delivery and returns · Orders in the app · Tell customers on WhatsApp and social media\n\n7. **One Business App or Five Separate Apps: Which Is Better?** → /features/\n   Meta: Billing, HR, website, WhatsApp and marketing in separate apps or one? What changes for a small business: logins, customer lists, cost and time.\n   H2: What a small business runs every day · The hidden cost of separate apps · One customer list for every app · One sign-in for the team · What one plan covers · When separate tools still make sense\n\n8. **How to Prevent Stock Shortages Using Low-Stock Alerts** → /billing-software/\n   Meta: Stop running out of stock: set a low-stock level for each item, get an alert before it runs out and reorder from supplier bills.\n   H2: Why stock runs out · Setting a sensible low-stock level · Where the alert shows · Reordering from a supplier bill · Stock across more than one store · Checking stock value\n\n9. **How to Manage Customer Enquiries, Quotations and Follow-ups** → /crm-software/\n   Meta: Keep every enquiry in one list, know who to call today, send a GST quotation on WhatsApp and follow up until it is won. Free CRM for small business.\n   H2: Where enquiries get lost · One list from website, WhatsApp and calls · New, talking, quote sent, won · A GST quotation as a PDF on WhatsApp · Follow-ups that remind you · When it becomes a sale\n\n10. **WhatsApp Payment Reminders for Small Businesses** → /whatsapp-chatbot/\n    Meta: Polite WhatsApp payment reminders for unpaid invoices: when to send, what to say, and how reminders stop once the customer pays.\n    H2: Why reminders work better on WhatsApp · Being polite and clear · When to send the first reminder · Reminders that stop when paid · Keeping track of who owes you\n\n11. **Festival Marketing Calendar for Tamil Nadu Businesses** → /social-media/\n    Meta: A year of festival posts for Tamil Nadu shops: Pongal to Deepavali, what to post, when to plan and how to keep posts in your own brand.\n    H2: The festivals that matter for local shops · Plan two weeks ahead · Wishes and offers · Posters in your colours · Approve, then post · After the festival\n\n12. **How Bakeries and Restaurants Can Manage POS, Orders and Stock** → /industries/food-and-drink/\n    Meta: POS billing for bakeries and restaurants: fast counter bills with UPI, ingredient stock, WhatsApp orders and staff shifts in one app.\n    H2: The counter rush · Billing with UPI, cash or card · When the internet drops · Ingredient and packed-goods stock · WhatsApp orders and questions · Staff, shifts and payslips · End-of-day sales and GST\n'

RULE = ("Free, honestly (3 Dec 2026): say \"Free …\" only where the free amount covers a small business for good (HR & staff "
		"10 staff at a time, 1 website, CRM, ready designs); where it is a trial amount (bills, orders, WhatsApp customers, posts, "
		"articles, designs) say \"Free to start\".")


def execute():
	if not frappe.db.exists("DocType", "QTT SEO Plan"):
		return
	doc = frappe.get_single("QTT SEO Plan")
	rows = {r.page: r for r in doc.pages}
	for page, (main, other, title, desc) in PAGES.items():
		row = rows.get(page) or doc.append("pages", {"page": page, "app": {"/features/": "Features", "/thoothukudi/": "Thoothukudi"}.get(page, "")})
		row.update({"main_keyword": main, "other_keywords": other, "title": title, "description": desc})
	doc.articles = ARTICLES
	if RULE not in (doc.rules or ""):
		doc.rules = ((doc.rules or "").rstrip() + "\n\n" + RULE).strip()
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()
