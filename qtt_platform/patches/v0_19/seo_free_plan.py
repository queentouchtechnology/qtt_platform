"""Desk › QTT SEO Plan: the "free" keyword plan (owner, 3 Dec 2026) — every app free to start, every service set up at no
cost, one plan later. Each page's main keyword, other keywords, search title and description; adds /features/. A copy of
qtt-os/website/KEYWORDS.md and apps8.SEO (the website reads these titles from Desk on every build)."""

import frappe

PAGES = {
	"/": ("free business software for small business", "business management software, all in one business app, small business software India, QTT OS",
		"Free Business Software for Small Business, 8 Apps | QTT OS",
		"Free to start: billing, HR and payroll, website, online store, WhatsApp chatbot, social media, articles and poster maker in one app. One plan when you grow."),
	"/features/": ("small business software features", "all in one business app, business management software features, QTT OS features",
		"All Features: Billing, HR, Website & WhatsApp | QTT OS",
		"Every feature of QTT OS in one list: GST billing and POS, attendance and payroll, website, store, WhatsApp AI, social posts and designs. All free to start."),
	"/pricing/": ("free business software price", "billing software price, payroll software price, WhatsApp chatbot price, one plan",
		"Pricing: Free to Start, One Plan for All 8 Apps | QTT OS",
		"Every app is free to start with a free amount. Then one plan for all 8 apps: billing, HR, website, store, WhatsApp, social media, articles and Studio."),
	"/hr-software/": ("free HR software", "free HRMS software India, free payroll software India, free attendance app for employees, HR software for small business",
		"Free HR Software, Payroll & Attendance App | QTT OS",
		"Free HR software for up to 10 staff: attendance app with GPS check-in, leave, expenses, shifts, payroll and payslips. One plan when your team grows."),
	"/billing-software/": ("GST billing software", "free billing software for small business, free GST billing software for mobile, POS software, free inventory software, free ERP software for small business in India",
		"GST Billing Software, Free to Start: POS & Stock | QTT OS",
		"GST billing software for small business, free to start: billing app on your mobile, POS with UPI, inventory with low-stock alerts, purchases and accounts."),
	"/website/": ("free website for business", "create website for business, website for small business, business website India",
		"Free Website for Business, Built and Hosted for You | QTT OS",
		"A free website for your business: pick a design, see it with your name and approve it. QTT builds, hosts and looks after it; you change it from the app."),
	"/online-store/": ("online store for small business", "free online store builder, create online store India, online store website",
		"Online Store for Small Business, Free to Start | QTT OS",
		"Create an online store for your small business, free to start: products, orders, stock and UPI payments in the app. QTT sets it up, hosts and secures it."),
	"/whatsapp-chatbot/": ("WhatsApp chatbot for business", "free WhatsApp chatbot, WhatsApp chatbot AI, WhatsApp automation, AI receptionist",
		"WhatsApp Chatbot for Business, Free to Start | QTT OS",
		"A WhatsApp AI chatbot on your own number, free to start: answers customers day and night in their language, sends reminders and hands over to your team."),
	"/social-media/": ("social media post maker AI", "free social media post maker, social media post generator, social media scheduler",
		"Social Media Post Maker AI, Free to Start | QTT OS",
		"AI social media post maker for business, free to start: posts written every week in your language, festival wishes and a scheduler. You approve each one."),
	"/articles-newsletters/": ("AI article writer", "blog writing AI, email newsletter, newsletter for small business",
		"AI Article Writer & Email Newsletter, Free to Start | QTT OS",
		"AI article writer and email newsletter for business, free to start: drafts from your own business details, ready to check, approve and schedule."),
	"/poster-maker/": ("free poster maker online", "poster maker AI, logo maker, flyer maker, poster maker app",
		"Free Poster Maker Online, AI Logos & Flyers | QTT OS",
		"Free poster maker for business: ready designs in your colours stay free; make posters, flyers, logos and menus with AI, free to start. Change it by asking."),
	"/crm-software/": ("free CRM software for small business", "free CRM for lead management, CRM software India, quotation software, sales CRM",
		"Free CRM Software for Small Business & Leads | QTT OS",
		"Free CRM software for small business: website enquiries, lead management, follow-up reminders and GST quotations sent on WhatsApp, all in one app."),
	"/business-suite/": ("website and WhatsApp set up for you", "free website for business, online store, WhatsApp chatbot, social media management",
		"Website, Store & WhatsApp Set Up Free for You | QTT OS",
		"QTT sets up your website, online store, WhatsApp AI receptionist and social posts at no cost, and you run them from one app. Free to start, one plan later."),
	"/tamil-nadu/": ("billing software in Tamil Nadu", "free billing software Tamil Nadu, HR software Thoothukudi, website design Tirunelveli",
		"Free Billing & HR Software in Tamil Nadu | QTT OS",
		"GST billing, POS, HR and payroll, CRM, website and WhatsApp chatbot for Thoothukudi, Tirunelveli, Chennai and all Tamil Nadu. Free to start, Tamil inside."),
	"/industries/small-business/": ("small business software India", "free ERP software for small business in India, free business software for small business",
		"Small Business Software India, Free to Start | QTT OS",
		"Small business software for India: billing, stock, HR and payroll, website and WhatsApp in one app. Free to start, then one plan for everything."),
}
RULE = ("Free, honestly (3 Dec 2026): say \"Free …\" only where the free amount covers a small business for good (HR & staff "
		"10 staff at a time, 1 website, CRM, ready designs); where it is a trial amount (bills, orders, WhatsApp customers, posts, "
		"articles, designs) say \"Free to start\".")


def execute():
	if not frappe.db.exists("DocType", "QTT SEO Plan"):
		return
	doc = frappe.get_single("QTT SEO Plan")
	rows = {r.page: r for r in doc.pages}
	for page, (main, other, title, desc) in PAGES.items():
		row = rows.get(page) or doc.append("pages", {"page": page, "app": "Features" if page == "/features/" else ""})
		row.update({"main_keyword": main, "other_keywords": other, "title": title, "description": desc})
	if RULE not in (doc.rules or ""):
		doc.rules = ((doc.rules or "").rstrip() + "\n\n" + RULE).strip()
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()
