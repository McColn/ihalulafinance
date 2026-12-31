# Company Management System

A Django web app for managing a company's employees, departments and who can
do what. It works on phones, tablets and desktops, and has a light and a dark
theme.

## Features

- **Sign in with email or phone number** and a password. Phone numbers match
  in any format (`0712 345 678`, `+255 712 345 678`, `255712345678`).
  Inactive employees cannot sign in.
  - **Verification code**: after the password, a 6-digit code is sent to the
    employee by email and by SMS (`OTP_BY_EMAIL`, `OTP_BY_SMS`; payment codes follow
    them too) and must be typed to finish signing in. Codes
    work once, for `OTP_MINUTES` (10), allow 5 wrong tries and can be sent
    again after 30 seconds. Turn this off with `LOGIN_OTP=false` in `.env`.
  - **Forgot password**: enter the work email, type the emailed code and
    choose a new password. The page looks the same whether or not the email
    belongs to an account.
  - **Administrators change passwords**: on an employee's page, the "…" menu
    has **Set password** (permission "Assign roles & set passwords"). The
    employee's other open sessions end when the password changes.
  - **Idle sign-out**: after `IDLE_TIMEOUT_MINUTES` (10) without activity
    the session ends. A warning with "Stay signed in" shows a minute before;
    typing or scrolling on a page keeps the session alive, across tabs.
    `IDLE_TIMEOUT_MINUTES=0` turns it off.
- **English and Kiswahili**: the **EN / SW** switch at the top of every page
  (and on the sign-in page) changes the language. The choice is saved on the
  employee's profile, so it follows them to any device, and in a cookie
  before signing in.
  New visitors get `LANGUAGE_CODE` from `.env` (`en` or `sw`). See
  [Translations](#translations) to change a word.
- **Employees** sidebar section:
  - **All employees**: summary cards (total, active, inactive, joined this
    month, contracts expiring soon, contracts expired), live search (name,
    email, phone, employee ID, job title), status tabs (all / active /
    inactive), filters for contract, department, employment type, role, gender
    and date joined (from / to), sorting (including "contract due soonest")
    and pagination. Filters
    show as removable chips, and the URL keeps them so a filtered list can be
    bookmarked or shared.
  - Add, view, edit and delete employees; activate or deactivate one, or many
    at once with the row checkboxes. Each gets an ID such as `EMP-00012`.
  - Profile page: personal details, employment (department, job title, type,
    manager, date joined, time with the company), roles, last sign-in,
    emergency contact, notes and direct reports. Photos can be uploaded.
  - **Contracts**: each employee can have a contract start date and due date
    (no due date = permanent). The list shows a badge such as "Ends in 12 days"
    or "Expired 5 days ago"; the profile shows a timeline with duration, days
    remaining and a warning when the contract is expiring or expired. The
    "expiring soon" window (default 30 days) is set in Company settings.
  - **Salary & deductions**: each employee can have a monthly gross salary,
    the statutory deductions that apply to them (NSSF, PAYE, HESLB, NHIF) and
    any number of other deductions (SACCOS, loans, advances…), each either a
    % of gross or a fixed amount. The form shows the take-home pay live as you
    type; the profile shows gross, every deduction, total deductions and
    take-home pay. PAYE uses the Tanzania mainland monthly bands on gross less
    NSSF and NHIF (`employees/payroll.py`); the NSSF, NHIF and HESLB rates and the
    currency are set in Company settings.
  - **Salary payment account**: each employee's bank (bank, branch, account
    name and number) and/or mobile money (network and number). Salaries go to
    the bank account when there is one, else to mobile money. Shown on the
    profile to the employee and to salary viewers; only people who may edit
    salaries can change it.
  - **Export** the filtered list to Excel (contract dates and status included;
    gross, deductions and take-home too for users who may view salaries).
  - **Roles & permissions**: create roles, tick what each may do, and give
    employees one or more roles.
- **My space** sidebar section, for everyone who signs in:
  - **My payslips**: opens on the latest payslip (gross, each deduction,
    take-home, what the company pays on top) with View PDF and Download, and
    arrows to step to older ones. The **All payslips** toggle lists every
    payslip by year with this year's totals. Employees without staff rights
    land here after signing in; nobody can open anyone else's payslip here.
  - **My profile**.
- **Payroll** (one sidebar link to the payroll history, with a **Run payroll**
  button; expenses are under **Cash flow**). Money boxes everywhere (salaries,
  deductions, request amounts) add thousands separators as you type.
  The payroll pages:
  - **Run payroll**: pick a month and year (one payroll per month; months
    already paid open their payroll instead, and nothing later than next
    month can be paid). Every active employee with a gross salary is listed
    with gross, NSSF, PAYE, HESLB, NHIF, other deductions, net pay and
    employer cost, under summary cards (employees, gross, deductions, net
    pay, employer contributions, total cost to company). Untick anyone who
    should not be paid; all totals update live. Employees whose deductions
    exceed their gross are flagged and cannot be paid.
  - **Submitting** saves the payroll as *Pending approval*, with a copy of
    every employee's figures and the rates used (later salary or rate changes
    do not alter it). Nothing is recorded yet and employees cannot see the
    payslips.
  - **Approvals** (one sidebar link, one page for every final decision):
    tabs **New** (to decide), **Approved** and **Cancelled**, a filter by
    kind (payment requests, payroll payments, payrolls), and counts at the top
    (including payroll payments still with the accountant). Each person sees
    only the kinds they decide: payment requests on their desk if they hold a
    rank that gives the final approval (Director / Ag. Director), payroll
    payments with "Final approval of payroll payments", payrolls with
    "Final approval". Money is approved with a one-time SMS code. Pending
    payrolls wait here. **Approve** (optional note) releases the
    payslips and splits the payroll into its payments (see "Paying the
    payroll"); each cost is recorded as a **separate expense record** when its
    payment is released with the director's SMS code;
    **Cancel** (reason required) records nothing and frees the month to be run
    again. Except for superusers, whoever submitted a payroll cannot approve
    it. The **History** tab lists every submit, approval and cancellation with
    who, when and the note. When the payments are released the costs are recorded as net salaries, PAYE, NSSF
    employee share, NSSF employer share, NHIF employee and employer shares,
    HESLB, SDL, WCF and one record per other deduction (e.g. SACCOS). They add
    up to the total cost to the company, ready for a balance statement.
  - **Paying the payroll**: approval also splits the payroll into
    **payments**, one per receiver, each with its own total: net salaries (one
    line per employee), PAYE, NSSF (employee + employer shares), NHIF, HESLB,
    SDL, WCF and one per other deduction (e.g. SACCOS). They add up to the
    total cost to the company.
    1. **Payment initiation → Payroll** (accountants): open a payment and
       confirm where the money goes. Each employee's line starts with the
       account on their profile (bank first, else mobile money); the accountant
       can change the account number, switch to mobile money or another bank
       for this payment only (profiles are not changed; changed lines are
       marked), or **Reset to profile details**. Institutions (TRA, NSSF…)
       start with the account used for the previous payroll, plus a control
       number / reference. **Pay** is refused while any receiver has no
       account; otherwise the payment goes for final approval and the
       approvers are notified.
    2. **Approvals** (permission "Final approval of payroll payments", e.g. a
       director): under **New**, tick the payments to release and press
       **Approve selected**; released ones are under **Approved**, returned
       ones under **Cancelled**.
       A 6-digit **one-time code** is sent to the approver's phone by SMS; it
       must be typed to release the money. The code works once, for 10 minutes
       (`APPROVAL_TOKEN_MINUTES`), allows 5 wrong tries, is stored only as a
       keyed hash, belongs to that approver only and covers exactly the
       payments (and amounts) it was sent for. An approver may instead
       **Cancel** a payment with a reason: nothing is paid and it goes back to
       the accountant, who can correct it and send it again. Whoever initiated
       a payment cannot approve it (superusers excepted).
    3. On approval the payments are marked **Disbursed** and **recorded in
       Expenses** (NSSF records its employee and employer shares, and so on;
       once all are released they add up to the total cost), each employee is told
       where their salary was sent ("CRDB Bank •••• 1111"). Without Snippe the
       transfers themselves are made by hand.
    - **SMS**: with `SMS_BACKEND=console` (the default) messages are printed in the
      terminal running the server; `SMS_BACKEND=beem` sends them with Beem Africa
      (`SMS_API_KEY`, `SMS_API_SECRET`, `SMS_SENDER_ID`). Try it with
      `manage.py send_test_sms 0712345678`. Other gateways are added in `core/sms.py`.
    - **With Snippe** (`SNIPPE_ENABLED=true`), the accountant can tick **Send the money
      with Snippe** (ticked at first for net salaries). The director's code then
      sends each receiver their own transfer (`payroll/sending.py`), in groups because
      Snippe limits the calls per minute: the payment's page sends the rest while it is
      open, and so does `manage.py check_payouts`. The payment shows **Sending the
      money** and expenses grow as the money arrives, with Snippe's fees apart.
      Receivers it could not pay return to the accountant alone, to be corrected and
      approved again; the paid ones are locked. Receivers Snippe cannot reach
      (T-Pesa, unknown banks, under TZS 5,000) are paid by hand and count as paid
      when the director approves. Cents are rounded to whole shillings.
    - A payroll whose payments were sent for approval or disbursed can no
      longer be deleted. Payrolls approved before this feature have no
      payments.
  - **Payroll history**: every payroll with its status (tabs: Pending,
    Approved, Cancelled) and totals; open one to see
    each employee, the expenses recorded and the rates used, download one or
    all payslips, or delete it (removing its expenses, so the month can be
    paid again).
  - **Payslips**: a PDF per employee per month (gross, each deduction,
    take-home and the employer's NSSF/NHIF share). Employees download their
    own from their profile; payroll staff can download anyone's.
- **Cash flow** (sidebar group, Finance) — money in and money out in one place:
  - **Cash flow**: every expense *and* every money in record, newest first,
    with Money in / Money out columns and totals, and cards for money in,
    money out and the net cash flow. Switch at the top between **All**,
    **Money in** and **Expenses**; filter by search, year, month, category,
    type (expenses) or how it was received (money in). **Excel** downloads
    exactly what is shown: a "Cash flow" sheet (one row per record, totals
    and net) and a "By month" sheet (in, out and net per month).
  - **Money in**: the money in records only; open one to correct or delete it.
  - **Expenses**: the expenses only (as before: payrolls, payroll payments and
    paid payment requests record them on their own), with the net pay /
    deducted from employees / paid by the company breakdown.
  - **Record money in**: date, description, category (sales, service fees,
    contract payment, grant, loan, capital, refund, interest, other), received
    from, amount, how it was received (bank, mobile money, cash, cheque), the
    company account it went into, a reference and an optional receipt.
    "Save & record another" keeps the form open for the next one.
- **Assets** (sidebar group, Operations) — the company's asset register:
  - **Asset register**: every asset with its photo, tag, category, status
    (in use, in store, under repair, lost or stolen, retired, disposed),
    condition, holder, location and book value. Cards show the assets in
    use and in store, the total book value, those under repair and those
    needing attention. Filter by search (tag, name, serial number, holder,
    location, supplier), category, status, condition, department, holder and
    "needs attention" (service due, warranty or insurance ending, in use
    without a holder); disposed assets are hidden unless asked for.
    **Excel** downloads the filtered register (an "Assets" sheet with totals
    and a "By category" sheet).
  - **Add asset**: only the name and category are required. Tags are
    numbered per category (IT-0001, VEH-0001…) unless you type your own.
    Optional: brand, model, serial number, description, photo, department,
    location, holder, purchase date, supplier, invoice, **purchase cost**,
    depreciation (none, straight line over a useful life, or reducing
    balance at a yearly rate) with a residual value, a **valuation** that
    replaces the calculated value, warranty, insurer, policy and cover
    dates, next service date, notes and an invoice file. "Record the
    purchase in expenses" adds it to the cash flow (only if it was not paid
    through a payment request). "Save & add a similar one" and **Duplicate**
    copy an asset for the next one of the same model.
  - **Asset page**: details, value (purchase cost, depreciation so far, book
    value today and the year-by-year **depreciation schedule**), maintenance
    records, warranty / insurance / next service with countdowns, and the
    full **history** (added, assigned, handed over, returned, status
    changes, maintenance, disposal). Actions: **Assign / Hand over** (the
    person is notified and the asset appears under their **My assets**),
    **Return** (with its condition and where it is kept), **Change status**,
    **Record maintenance** (cost optionally recorded in expenses, next
    service date, status afterwards), **Dispose** (sold, scrapped, donated,
    written off, returned to the supplier; an amount received can be
    recorded as money in, "Sale of assets") and **Restore** a disposal made
    by mistake. Edit and Delete are separate permissions.
  - **Maintenance**: services overdue or due in the next 30 days (the
    number on the sidebar link and a dashboard task), warranties and
    insurance ending, and the history of every job with this year's cost.
  - **Categories**: name, tag prefix, colour and the default useful life
    suggested for depreciation.
  - **My assets** (under My space, shown to anyone holding company
    property) and an **Assets held** card on each employee profile.
- **Budget** (sidebar group, Finance) — what each department plans to spend,
  and how much of it is used:
  - **Budget periods**: yearly, half-yearly or quarterly. The dates are suggested
    from **Settings → Budget** (the month the budget year starts, and how long a
    period lasts), e.g. July to June. Periods cannot overlap; a new period can
    copy every item and planned amount from an earlier one; a period can be closed.
  - **Budget items**: each department's items for the period (e.g. Office
    supplies, Staff travel), the kind of spending and the planned amount.
  - **Every payment request is charged to a budget item** once a period is open.
    The form first shows the **Department**: the requester's own, filled in and
    fixed. People with "See every department's budget" may choose
    another department. The **Budget item** list then
    shows only that department's items, and the requester sees what is left
    on the chosen item as they type the amount. A request cannot ask for more than is left;
    a finished item cannot be chosen at all.
  - **Reserved, used, given back**: while a request is under review or
    awaiting payment its amount is *reserved* on the item; once paid it is
    *used*; a cancelled request gives it back. The final check happens as the
    request is saved, so two people cannot both take the last of an item.
  - **At every step** (head of department, Director, accountant) the request
    shows a **Budget** card: planned, added, budget, used, reserved by other
    requests, left before this request, this request, and left after it.
  - **Adding funds**: when an item runs out, someone with "Adjust budgets" (the
    accountant) adds funds to it, or reduces it, with a reason. Each change is
    kept with who made it and when, and the head of the department is notified.
    A reduction cannot take an item below what is already used and reserved.
    The sidebar shows accountants how many items of the open period are finished.
  - **Budget tracking**: planned, added, budget now, used, reserved, the
    difference (budget − used) and what is left, per item, per department and for
    the company, with a bar for each item and filters (department, status:
    finished / running low / available). Downloads to Excel.
  - **Fund additions**: every addition and reduction in a period, with totals
    added, reduced and the net change. Downloads to Excel.
  - Heads of department see their own department's budget without any permission,
    and may open (read only) every payment request charged to it.
- **Reports & books** (sidebar group, Finance) — double-entry books built from
  every record, and a report of the whole company:
  - **How the books are kept**: nothing is typed twice. Each money in record,
    expense (payroll payments and paid payment requests included) and asset in
    the register is turned into a balanced debit and credit when a report is
    opened (`accounting/ledger.py`):
    money in → Dr cash/bank/mobile money, Cr revenue (or loans, or owners'
    capital); expense → Dr the expense account, Cr the account it was paid
    from (payroll from the bank, a payment request from its payment method);
    an asset bought and paid → Dr property & equipment, Cr bank (not an
    expense); an asset entered at cost without a payment → Cr opening balance
    equity; depreciation year by year → Dr depreciation, Cr accumulated
    depreciation; a disposal removes cost and depreciation, and the money
    received less the book value is the gain or loss. Because every posting
    balances, the trial balance and the balance sheet always balance, and each
    statement shows a **Balanced** check.
  - **Balance sheet** (any date, compared with another): current and
    non-current assets, liabilities, equity with retained earnings and the
    profit of the year to date. A warning appears when cash or bank is below
    zero (usually missing opening balances).
  - **Income statement** (this month, last month, this quarter, this year,
    last year or any dates) with the same period a year earlier, profit and
    margin. Staff costs are gross pay plus employer contributions.
  - **Trial balance** (any date): every account's debit or credit balance and
    the totals. The financial year is the calendar year; earlier years'
    results are closed into retained earnings.
  - **Accounts & ledger**: the chart of accounts with balances (a standard
    chart is added by the migration; accounts the system posts to are marked
    *auto*), and each account's ledger with the balance brought forward,
    every posting linked to its record, and a running balance.
  - **Journal entries**: what the system cannot know — loans repaid, bills
    owed, invoices not yet paid, corrections. An entry is saved only when its
    debits equal its credits (live totals while typing); it can be reversed
    or deleted. **Opening balances**: the bank, cash and loans on the day
    before you started; the difference goes to opening balance equity.
  - Every statement downloads as **Excel** and prints cleanly.
  - **Company report**: one page over any period with money in and out per
    month (chart and table), money in and expenses by category, the result
    and the financial position, payroll (gross, deductions, take-home,
    employer cost, per month), payment requests (by status, category and
    department), assets (cost, book value, bought, disposed, maintenance),
    leave (days by type and department), documents and people. **Excel**
    downloads it as a workbook (summary, monthly cash flow, categories,
    payroll).
- **Leaves** (sidebar group, Workspace) — leave accounting for every employee:
  - **My leaves**: a card per leave type with the days left, taken, waiting,
    carried over and adjusted this year, the applications, and who will
    approve them. **Apply for leave** (a popup) counts the days while you
    choose the dates (weekends and public holidays left out for types counted
    in working days) and says how many will be left.
  - Days are held from the balance while a request waits and taken off once
    it is approved; a rejected or cancelled request gives them back.
  - **Leave approvals**: requests waiting for you along the leave flow (or for
    a leader you act for), with the days short and who else in the department
    is away. If a type has too few days left, the last approver cannot approve
    it as it is: they **count it against another leave type** (e.g. unpaid
    leave), which is kept in the minutes.
  - **Sick leave**: after applying, the employee downloads the certificate
    form (PDF with the request's details and a part for the doctor), has it
    signed and uploads it. Until then they see a red count on the sidebar.
    HR verifies it on **Certificates** or sends it back to be uploaded again.
    Certificates and attachments are private files, opened only through the
    app by the employee, the approvers and HR.
  - **Leave calendar**: a month grid of who is away each day (weekends,
    public holidays and today marked; "+N more" on busy days), the busiest
    day, and a list of everyone away that month with their dates. HR sees the
    whole company with the leave type, filters (department, type, name) and
    can include requests still waiting for approval. Everyone else sees their
    own department and the people they supervise or head, shown only as
    "On leave" so the reason (e.g. sick leave) stays private.
  - **All leaves** (HR): who is away today and starting soon, filters
    (year, month, type, status, department, certificate), **Excel**, and
    **Record a leave** for someone (e.g. sick leave phoned in, past dates
    allowed). **Balances**: days left per employee and type, and **Adjust a
    balance** (opening balances, corrections, kept with a reason).
  - **Settings → Leave settings**: leave types (days per year or no limit,
    working or calendar days, paid, men/women only, carry-over, most days in
    one request, notice, may be backdated, certificate needed), the
    **approval flow** (supervisor, head of department, a leadership rank, a
    role or a named person, in order; a step with nobody to act is skipped,
    and with no step HR decides) and the **public holidays**. The common
    types (annual 28, sick, maternity 84, paternity 3, compassionate,
    study, unpaid), a Supervisor → Head of department → HR flow and the
    Tanzanian public holidays are added by the migration.
  - A **Leaves** card on each employee profile shows their balances and
    leaves for the year (seen by the employee, their supervisor and HR).
- **Payment requests** (dokezo) — one sidebar link to a single list of every
  request you wrote or were tagged on (tabs: All, Waiting for me, Sent by me,
  I took part). A payment climbs the leadership ranks one step at a time, like
  a government minute file; nobody can skip a rank or tag another department.
  1. **New dokezo** (a popup on the list): subject, category, amount, purpose
     and an optional attachment. While a budget is open the **department** is
     the one on the requester's profile; without one they are told to have it
     added first (people who see every budget may choose another). **Who should
     be paid?** is the requester's own account (from their profile) or a
     **supplier**: account name, type (bank, mobile money or Lipa namba), bank
     or network, and number. The leaders see it, and it fills in the
     accountant's payment form. "Send to" is a search box that only offers
     the **next rank up in your own department**.
  2. **Whoever holds it** adds a minute and **forwards** it to the next rank:
     Staff → Supervisor → Head of department / Manager → Director (if a
     department has no supervisor or head, it goes to the next rank that
     exists, and finally to the Directors).
  3. Only a **Director** (or Ag. Director) **approves** it and sends it to an
     accountant (only people with the **Payment initiation** permission are
     offered), on the request or from the **Approvals** page. No money moves
     yet. A Director may also pass it to another Director.
  4. **Payment initiation** (one sidebar link, role permission "Payment
     initiation", e.g. for accountants): every approved request waits there,
     those tagged to you first (the **Payroll** tab holds the payroll
     payments, see above). An accountant can pass it to a fellow
     accountant; anyone with the permission **makes the payment**: method
     (bank, mobile money, Lipa namba, cheque, cash), bank or network, account name and
     number and an invoice (the payment reference, `PAY-2026-0012` for
     `DKZ-2026-0012`, is made by the system), and ticks **Receipt required after
     payment** when the requester must bring back a receipt. **Pay to** the
     employee who asked fills in the account from their profile (bank account,
     else mobile money; changing the method switches between them), and every
     detail can be changed for that payment. The **amount is
     the one the Director approved** and cannot be changed.
  5. **SMS code**: saving the details sends a one-time code to the accountant,
     who types it to **complete the payment**. The request is paid at once and
     **recorded in Expenses**. The code covers that request, amount and account
     as they stand and works once; correcting a detail needs a new code. It
     does not go back to the Director, who is notified of the amount and the
     account it was paid to.
     **With Snippe** (`SNIPPE_ENABLED=true` in `.env`), the accountant can tick
     **Send the money with Snippe** for bank and mobile money accounts: the code
     then makes Snippe send it, the request shows **Sending the money**, and it is
     paid and recorded in expenses (with Snippe's fee) only when the money
     arrives. Meanwhile it cannot be changed, cancelled or paid again. If Snippe
     refuses or the payment fails, it returns to the accountant with the reason;
     if the money is sent back later, the request is unpaid again. Unticked (or
     for cash, cheque and Lipa namba), a payment made by hand is recorded.
  6. **Receipt** (only if the accountant ticked it): once paid, the requester
     gets a notification to **upload the receipt** on the request page, and a
     **red number** on the Payment requests sidebar link counts their paid
     requests still missing one (the list shows a banner and a **Receipts to
     upload** tab). The accountant who prepared it may upload it for them;
     the accountant and the Director are told when it is in. Payment
     initiation flags "Receipt missing" on paid requests. Without the tick,
     nobody is asked. Each uploaded receipt is also copied to the
     **Payment receipts** folder of the documents library (created with the
     first one; category Financial record, number `…-RCT`, confidential for PDFs
     and images). The people on the payment
     request can always open it.
  - Anyone already on the dokezo can **cancel** it with a reason.
  - A dokezo is private: only the people tagged on it (and anyone acting for
    them) can open it and its attachments, plus the head of the department whose
    budget it is charged to (read only); "See every payment request"
    (e.g. auditors) sees them all.
  - The detail page shows the minutes as a conversation and, at the side,
    the **stages** from bottom (the requester) to top (the latest desk).
- **Employee actions**: each row on the employee list has a ⋮ menu with
  View profile, Edit, Activate / Deactivate, **Log in as** and Delete (only the
  actions you are allowed are shown; the profile's "More" menu has the same).
- **Log in as** (permission "Log in as another employee"): opens the system as
  that employee, to see exactly what they see and help them. An orange banner
  stays on every page with **Back to my account**. You cannot log in as
  yourself, as an inactive employee, or as a superuser (unless you are one),
  cannot start a second one, and cannot change their password meanwhile.
  Every start, return, sign-out and submitted change is written to
  `logs/impersonate.log` (who, as whom, when, which page; never what was typed). Keep it in your backups.
- **Leadership ranks** (Settings → Leadership ranks): the ladder payment
  requests climb, managed as data. Each rank has a name, a level (higher is
  more senior), who can be tagged (**within their department** or
  **company-wide**), whether it **gives the final approval**, whether
  **department heads hold it**, a colour and a description. A request goes to
  the next rank up that has someone (empty ranks are passed over, none can be
  skipped). The standard ladder — Staff (10), Supervisor (20), Head of
  department / Manager (30, department heads), Director (40, company-wide, final
  approval) — is seeded on install; `python manage.py seed_ranks` or "Add any
  missing standard rank" restores missing ones. At least one rank must give the
  final approval. Deleting a rank drops its holders to the lowest rank, which
  is also the rank of anyone without one. The employee form's rank list and the
  employee filter "Leadership rank" read from these ranks; only people with
  "Assign roles & set passwords" can change an employee's rank.
- **Acting leaders (Ag. / Kaimu)** (Employees → Acting leaders): when a leader
  is away, an acting person is appointed for a period. While it runs the
  leader is not offered; the acting person is offered in their place, labelled
  "Ag.", and can act on everything already waiting on the leader's desk
  (including the Director's final approval). It ends by itself on the last
  day, or early with "Leader is back". Leaders appoint their own stand-in;
  "Appoint acting leaders" (e.g. HR) may appoint one for any leader. The
  acting person and the leader are notified.
- **Documents** (sidebar → Documents): the people allowed to create folders set
  them up; everyone uploads into any folder. Nobody gets a folder of their own
  automatically. Uploading needs no approval; opening or downloading someone
  else's files needs access, given on request or shared directly.
  - **Uploading**: open a folder and choose **Upload here**, or **Upload file**
    on the library page and pick the folder. It asks only for the file, an
    optional title (the file name otherwise), a category and an optional
    summary. The file gets an **automatic file reference**: the initials of the
    top folder, the year and a number, e.g. `HR/2026/0003`. New uploads are
    non-confidential; payment receipts are kept confidential automatically.
  - **Top tabs** on every documents page: **All folders**, **My files**
    (everything you uploaded, in any folder), **With access** (folders where you
    can open at least one file), **No access**, **Access requests** and
    **Granted access**, each with a count. Folder cards show **Full access**,
    **Access granted**, **Some files** or **Upload only**.
  - **Everyone sees every folder and file name**, but opens and downloads only
    their own uploads and what they were given access to. Locked files show 🔒
    "No access · Request", and their summary stays hidden.
  - **Access requests**: on a locked file (never a whole folder), a person asks to
    **open**, **download** or **both**, with a reason. Everyone holding "Give
    file access" (e.g. accountants) gets a notification and an **email** with a
    link to the request (sent with the `EMAIL_…` settings of `.env`). They
    choose exactly what to allow (open only, download only, or both), optionally
    **until a date**, or decline with a reason. The requester may cancel while
    it waits.
  - **Share access**: the same people can give access without a request, from a
    folder, a file or the button on a file's row: tick **departments** and/or
    **people**, choose what they may do and, optionally, an end date. A
    department's access follows its members: it covers whoever is in it (or
    heads it) today. Nobody can give access to themselves, nor to their own
    department for something they cannot open.
  - Access to a folder covers its subfolders and files added later. **Who has
    access** on each folder and file, and **Granted access → Everyone's
    access**, list it all, with a button to **withdraw** it.
  - **Confidential** files must be PDFs or images. They open only inside the
    app as page images with a "CONFIDENTIAL" watermark plus the viewer's name
    and the time, and are never downloaded. Files someone may open but not
    download are also shown as page images only.
  - **Create and manage folders** (permission): create folders (folders inside
    folders) or add the standard structure in one click (Administration,
    Finance, Human resources, Legal & contracts… — also
    `python manage.py seed_documents`, which adds a "Librarian" role too),
    rename and delete them, and **move** files between folders. **See all
    files** (e.g. auditors) opens and downloads every file.
  - Files are kept in `private_media/` (outside `media/`), never reachable by
    URL. Uploads, moves, grants, withdrawals, every opening and every
    download are recorded in the file's **Activity**.
- **Notifications**: everyone tagged, the requester at every step and
  everyone involved on cancel/payment get a notification. Unread counts show
  on the bell at the top and on **My space → Notifications**; opening one
  marks it read and goes to the request.
- **Settings** sidebar section:
  - **Departments**: add / edit (in a popup) and delete, with a colour, code,
    description and head of department. Deleting one keeps its employees.
  - **Leadership ranks**: the approval ladder (see above).
  - **Company settings**: company name, logo, motto, contact details (email,
    phone, website, address), the contract warning window and payroll rates
    (currency, NSSF, NHIF and HESLB %) and employer contributions (NSSF and
    NHIF employer shares, SDL 3.5% and WCF 0.5% by default; 0 turns one off). The name, logo
    and motto appear in the sidebar, on the sign-in page, as the browser-tab
    icon, in emails and in Excel exports.

## Chats

`/chat/` lets everyone whose role allows it talk to colleagues, one to one or in groups (`chat/`).

- Roles decide who may use the chat, create groups, send voice notes, send photos and files, and delete their
  own messages (**Roles & permissions → Chats**). People who may not use the chat do not see it and cannot be
  written to. When this was introduced, existing roles received all five, and employees without a role received
  the role "Chat user".

- Text, emoji, voice notes (up to 5 minutes), photos and files (up to 25 MB), replies, delete for everyone,
  read ticks, "typing…", online / last seen, search, and an unread count in the menu and top bar.
- Group admins rename the group and add, remove or promote people. Someone added later sees only what is
  written after they joined.
- Only the people in a chat can read it, and whoever has "Log in as another employee" while logged in as one of
  them. They can also write in that person's name (recorded in `logs/impersonate.log`). Looking does not mark messages as
  read or show the person online. Files are kept in the private storage.
- **Voice notes need https** (or `localhost`): browsers do not give a page the microphone over plain http.
- The page asks the server for news every few seconds, so no extra service is needed. These checks do not
  count as activity for the idle sign-out.

After updating a server: `python manage.py migrate` and `python manage.py collectstatic`, then restart.

## Translations

The Swahili texts live in `locale/sw/LC_MESSAGES/django.po` (msgid = English,
msgstr = Kiswahili). GNU gettext is not needed:

```bash
python manage.py translations            # find new texts, update django.po, compile django.mo
python manage.py translations --missing  # list texts that have no Swahili yet
python manage.py translations --compile  # only compile after editing django.po
```

Edit `django.po` in any text editor or Poedit, run the command, then restart
the server. In templates mark text with `{% translate "..." %}` (and
`{% load i18n %}`); in Python with `gettext` / `gettext_lazy`, using `{0}`
placeholders with `.format(...)` rather than f-strings. Texts written by
`app.js` are listed in `core/js_texts.py` and read with `T("...")`. A test
fails while any text has no Swahili. Stored notifications and the minutes
people type stay in the language they were written in.

## Permissions

Every page and button checks a permission. An employee has the permissions of
all their roles; a **superuser** ("Full access" on the employee form) has every
permission. An employee with no role can only see their own profile.

| Area | Permissions |
| --- | --- |
| Employees | view, add, edit (incl. status), delete, export to Excel, assign roles & set passwords (and leadership rank), appoint acting leaders for anyone, log in as another employee |
| Salaries | view salaries & take-home pay, edit salaries & deductions (everyone can always see their own) |
| Payroll | view payrolls & download any payslip, run payroll (submit for approval), final approval (approve / cancel), final approval of payroll payments (release the money with an SMS code), delete payroll (everyone can download their own approved payslips) |
| Payment requests | see all requests (auditors), payment initiation (be tagged to pay, record payments, confirm payroll payment accounts and send them for approval). Writing, forwarding and cancelling need no permission — holding the dokezo is enough; the final approval follows the **Director** rank, not a role |
| Documents | create and manage folders (and move files), see all files (auditors), give file access (answer requests, share with people or departments). Uploading to any folder and requesting access need no permission |
| Chats | use the chat, create groups, send voice notes, send photos and files, delete own messages. Managing a group follows from being its admin, not from a role |
| Leaves | see every leave and balance, manage leaves (record for others, adjust balances, verify certificates, decide when no flow step applies), leave settings (types, flow, holidays). Applying and approving along the flow need no permission |
| Assets | view the register (and Excel), add, edit / assign / return / maintain / dispose, delete, manage categories (anyone can see the assets they hold) |
| Budget | see every department's budget (and download it), plan budgets (periods, items and planned amounts), adjust budgets (add or reduce funds on an item, with a reason). Heads of department always see their own department's budget and the requests charged to it |
| Reports & books | view the company report, view the financial statements (balance sheet, income statement, trial balance, ledgers, journal), keep the books (journal entries, opening balances, chart of accounts) |
| Cash flow | view expenses, view money in (each also allows the Excel download of what it shows), record money in, correct money in, delete money in |
| Departments | view, add, edit, delete |
| Company settings | edit |
| Roles & permissions | view, add, edit, delete |

Safeguards against giving yourself more power:

- You can only tick permissions you hold yourself when editing a role, and only
  give roles whose permissions you hold.
- Only superusers can change, delete or reset the password of a superuser, or
  make someone a superuser.
- Nobody can delete, deactivate or demote their own account.

The list of permissions offered is in `accounts/permissions.py`.

## Requirements

- Python 3.9 or newer
- Django 4.0 (see `requirements.txt`; 4.0 still supports MySQL 5.7)
- SQLite (default, built in) or MySQL 5.7+ / MariaDB 10.2+

## Setup

```bash
python -m venv venv
venv\Scripts\activate            # Windows
source venv/bin/activate         # Linux / macOS
pip install -r requirements.txt

copy .env.example .env           # Windows  (cp on Linux / macOS), then edit it
python manage.py migrate
python manage.py createsuperuser # your own administrator account
python manage.py runserver
```

Open http://127.0.0.1:8000/ and sign in with the superuser's email. The
verification code is printed in the terminal while `EMAIL_MODE=console`.

To try the system with sample data (7 departments, 3 roles, 48 employees whose
password is `Demo@12345`):

```bash
python manage.py seed_demo
```

To try the Approvals page, `python manage.py seed_approvals` adds payment
requests on a Director's desk, a payroll waiting for approval, an approved
payroll whose payments are in every state, and some already approved or
cancelled, some money in for the cash flow, with these logins (password `Demo@12345`): `director@example.com`,
`accountant@example.com`, `hr@example.com`, `staff@example.com`.
`--reset` makes them again (run without it on a database seeded before the
cash flow existed, it only adds the money in records). SMS codes are printed in the server console.

`python manage.py seed_assets` adds a sample asset register (categories, about 30 assets with holders,
maintenance, services due, a disposed asset); `--reset` makes it again.

`python manage.py seed_leaves` adds a year of sample leave for the existing employees (taken, waiting, on leave today, sick leave certificates to upload and to verify, a rejected request and some counted against unpaid leave); `--reset` makes it again.

`python manage.py seed_budget` creates the current budget period with items for every department (sized from what each really spends), charges this period's payment requests to them and records two fund changes; `--reset` makes it again.

`python manage.py seed_books` adds demo opening balances (bank, cash, mobile money, owners' capital, a loan) and a few journal entries (bank charges, loan repayments, an unpaid bill and an unpaid invoice); `--reset` makes them again.

Don't run `seed_demo`, `seed_approvals`, `seed_assets`, `seed_leaves`, `seed_books` or `seed_budget` on a production database.

### Using MySQL

Create an empty database, then set it in `.env`:

```
DB_ENGINE=mysql
DB_NAME=company_mgt
DB_USER=...
DB_PASSWORD=...
```

and run `python manage.py migrate`. On Linux, `mysqlclient` needs the MySQL
client headers first (`sudo apt install default-libmysqlclient-dev build-essential pkg-config`).

## Production

In `.env`: `APP_ENV=production`, a long random `SECRET_KEY`, `ALLOWED_HOSTS`,
`CSRF_TRUSTED_ORIGINS` (with HTTPS), and `EMAIL_MODE=smtp` with your mail
server so sign-in and password reset codes are sent (with `EMAIL_MODE=console`
they are printed in the terminal running the server). Codes go by email and, with
`SMS_BACKEND=beem`, by SMS to the phone number on the person's profile. With `PAYMENT_OTP=false` payments need
no code: the person checks a last page and confirms. Restart the app after changing it. Then:

```bash
python manage.py migrate
python manage.py collectstatic
```

To collect money, **Cash flow → Record money in** opens on **Collect with Snippe**
(money received another way is under **Already received**): it sends a
payment prompt to a customer's phone (permission "Record money in"). Once they pay
it is recorded in money in, with Snippe's fee as an expense; if they do not,
nothing is recorded and they can be asked again.

To send the money of payment requests and payrolls (and collect) with **Snippe**, fill in the `SNIPPE_...` values in
`.env`. A sandbox key (`snp_test_`, no real money; its expenses are marked
`[TEST]`) works only with `APP_ENV=local`, a live key only with
`APP_ENV=production`. Set `SNIPPE_WEBHOOK_URL=https://your-domain/webhooks/snippe/`
with its signing secret, and run this every few minutes (cron) in case a message
from Snippe is missed:

```bash
python manage.py check_payouts
```

Serve the app with a WSGI server (e.g. gunicorn or mod_wsgi), and serve
`staticfiles/` at `/static/` and `media/` at `/media/` from the web server.

## Tests

```bash
python manage.py test
```

## Project layout

```
project/     settings (read from .env), URLs
core/        company settings, page layout, sidebar, styles (static/core/css/app.css), scripts, SMS (sms.py), one-time approval codes (tokens.py)
accounts/    sign-in, passwords, roles & permissions
employees/   Employee and Department models, list/filters, forms, Excel export, salary maths (payroll.py), seed_demo
payroll/     monthly payrolls, payslip PDFs (payslip.py), payroll logic (services.py), paying a payroll (disbursement.py; with Snippe: sending.py)
finance/     cash flow: expenses and money in (cashflow.py), Excel download (excel.py), collecting money with Snippe (collect.py)
payments/    payment requests (dokezo): models, workflow (services.py), payment initiation, sending money with Snippe (payouts.py; the API in snippe.py)
assets/      asset register: models (depreciation in models.py), actions (services.py), filters & Excel (register.py), seed_assets
budgets/     budget periods, items and fund changes (models.py), figures and the check on each request (services.py), Excel, seed_budget
accounting/  books: chart of accounts & journal (models.py), double entry from every record (ledger.py), statements (statements.py), company report (company_report.py), Excel (excel.py), seed_books
leaves/      leave types, flow & holidays (Settings), requests and balances (services.py), certificate form PDF (certificate.py), seed_leaves
documents/   folders, uploads, access requests, sharing with people and departments (services.py), watermarked viewer (watermark.py)
```

The `Employee` model is also the sign-in account (`AUTH_USER_MODEL`), so
every employee record can have a login.

### Adding a section to the sidebar

A module that needs a final decision adds a section to the Approvals page
(`core/approvals.py`: what is new, approved and cancelled) and counts what
waits in `count_new`, which feeds the sidebar badge.

Add an entry to `MENU` in `core/navigation.py` with the URL name and the
permission needed to see it.
