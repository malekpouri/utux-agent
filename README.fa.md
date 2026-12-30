<p align="center">
  <img src="docs/assets/logo.svg" width="96" height="96" alt="نشان utux: دو کروشه با یک علامت تیک میان آن‌ها">
</p>

<h1 align="center">utux Agent</h1>

<p align="center" dir="rtl"><strong>پژوهشی که می‌شود ردش را گرفت.</strong><br>Research you can trace.</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-blue.svg" alt="Licence: Apache-2.0"></a>
  <a href="https://github.com/malekpouri/utux-agent/actions/workflows/ci.yml"><img src="https://github.com/malekpouri/utux-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center"><a href="README.md">English</a></p>

<div dir="rtl">

utux Agent چارچوبی متن‌باز است که یک پروژهٔ پژوهشی محاسباتی را از ایده تا
دست‌نوشتهٔ بازبینی‌شده پیش می‌برد. ویژگی اصلی آن ردپذیری است: هر ادعا در
خروجی باید به شاهدی بررسی‌شده در یک منبع ارجاع‌شده یا به یک نتیجهٔ محاسبه‌شده
برسد، و هر گام، هر فراخوانی مدل و هر تأیید انسانی ثبت می‌شود. مدل فقط
پیشنهاد می‌دهد؛ این‌که ادعایی پشتیبانی می‌شود یا نه را تنها قاعده‌های ثابت و
آزموده تعیین می‌کنند.

## وضعیت

utux در حال توسعه است و هنوز نسخهٔ منتشرشده‌ای ندارد. هیچ رقمی از دقت
اعلام نمی‌شود: این رقم‌ها از ارزیابی آزمایشی روی مجموعهٔ مرجع می‌آیند که
هنوز اجرا نشده است.

**آنچه امروز کار می‌کند:**
- **پروژه‌ها:** `utux init` پروژه می‌سازد، `utux validate` همهٔ قراردادهای
  فایل را بررسی می‌کند، و یک گزارش رویداد فقط‌افزودنی هر کنش را ثبت می‌کند.
  پروژه قفل می‌شود و ویرایش دستی `utux.yaml` ثبت می‌شود.
- **اجراها:** ایده‌پردازی، مرور ادبیات، طراحی روش، پیاده‌سازی و آزمایش با
  دروازه‌های تأیید اجرا می‌شوند (`utux run`، `utux approve`، `utux status`). هر فراخوانی مدل ثبت و
  از بودجه کسر می‌شود، و زیر سیاست دادهٔ `local_only` رد می‌شود.
- **اجرای کد در محیط ایزوله:** کدی که مدل می‌نویسد فقط در یک sandbox
  سخت‌گیرانهٔ Docker اجرا می‌شود، و عددهای آن با مانیفست اجرا به
  رکوردهای نتیجه تبدیل می‌شوند.
- **منابع علمی:** OpenAlex، arXiv و Crossref، و PubMed از راه BioMCP، یک
  سرور MCP که فقط پس از `utux mcp approve` اجرا می‌شود. بررسی وجود ارجاع‌ها
  هم هست.
- **بررسی پشتیبانی ادعا:** شش گام S1 تا S6 از RFC-001 به‌صورت ماژول‌های
  آزموده وجود دارند، و هر گامِ مدل یک آزمون زنده دارد.
- **مجموعهٔ مرجع:** ابزارهای مجموعهٔ ارزیابی، و نسخهٔ v0 آن که به‌عنوان
  مجموعهٔ آزمایشی ثابت و قفل شده است.

**در دست انجام:**
- `utux verify`: بررسی یک سند Markdown در برابر فایل BibTeX آن، از ابتدا تا
  انتها.
- ارزیابی آزمایشی بررسی ادعا روی بخش `dev` مجموعهٔ مرجع.
- نویسنده و بازبین، و کل مسیر از پرسش تا دست‌نوشته.

## بررسی پشتیبانی ادعا

هر ادعا در شش گام در برابر منبع‌هایی که به آن‌ها ارجاع می‌دهد بررسی می‌شود
(RFC-001). یک نقل‌قول فقط وقتی پذیرفته است که کد آن را کلمه‌به‌کلمه در منبع
ذخیره‌شده پیدا کند.

</div>

<p align="center"><img src="docs/assets/verification.svg" alt="شش گام: S1 ادعاها، S2 شواهد، S3 توافق، S4 دامنه، S5 نظر دوم، S6 تصمیم"></p>

<div dir="rtl">

## مرحله‌های یک پروژه

مشخصات فنی شش مرحله تعریف می‌کند. امروز مرحله‌های ۱ تا ۵ اجرا می‌شوند و
نگارش و بازبینی برنامه‌ریزی شده است.

</div>

<p align="center"><img src="docs/assets/research-flow.svg" alt="شش مرحله از ایده‌پردازی تا نگارش و بازبینی، با دروازه‌های تأیید و بازگشت‌ها"></p>

<div dir="rtl">

## شروع سریع

به Python 3.12 یا جدیدتر، [uv](https://docs.astral.sh/uv/)، git 2.28 یا
جدیدتر و Linux نیاز دارید. این فرمان‌ها هیچ مدلی را فرانمی‌خوانند و کلیدی
لازم ندارند:

</div>

```bash
git clone https://github.com/malekpouri/utux-agent.git
cd utux-agent
uv sync
uv run utux --help
uv run utux init my-project --budget-usd 20 --data-policy local_only
uv run utux validate my-project
uv run utux status my-project
uv run utux cost my-project
uv run utux schema export my-schemas
```

<div dir="rtl">

`init` پوشهٔ پروژه را با `utux.yaml`، گزارش رویداد و یک مخزن git می‌سازد.
`validate` فایل‌های آن را بررسی می‌کند، `status` و `cost` وضعیت و بودجه را
نشان می‌دهند، و `schema export` برای هر قرارداد فایل یک JSON Schema
می‌نویسد. زیر `local_only` هیچ فراخوانی به سرویس بیرونی نمی‌رود.

اجرای نخست با یک مدل واقعی، از جمله کار نمونه تا دروازه‌های تأیید آن، در
[اجرای نخست با یک مدل واقعی](docs/toy-run.md) (به انگلیسی) آمده است.
پروژه‌ای که پرسش دارد از ایده‌پردازی شروع می‌شود و پروژه‌ای که فرضیه دارد از
مرور ادبیات؛ این مرور عبارت‌های جستجویی را که از فایل‌های شما نوشته می‌شوند به
OpenAlex و arXiv می‌فرستد. `utux run` این را همراه با یک برآورد پیش از شروع
می‌گوید، و `utux run my-project --from methodology` هر دو مرحله را کنار می‌گذارد.

## مستندات

- **سندهای طراحی:** [مشخصات فنی](docs/spec.md)،
  [RFC-001: بررسی پشتیبانی ادعا](docs/rfc/RFC-001.md)،
  [RFC-002: مجموعهٔ مرجع و ارزیابی](docs/rfc/RFC-002.md)، و
  [تصمیم‌های معماری](docs/adr/).
- **پروتکل ارزیابی:** [docs/eval/protocol.md](docs/eval/protocol.md).
- **راهنماها و مرجع‌ها:** پوشهٔ [docs](docs/)، برای نمونه
  [اجرای یک پروژه](docs/cli-runs.md)، [مرجع `utux.yaml`](docs/utux-yaml.md)
  و [دفتر ادعاها](docs/claim-ledger.md).
- [مشارکت](CONTRIBUTING.md) و [امنیت](SECURITY.md).

مستندات به انگلیسی است.

## توسعه

</div>

```bash
uv sync                      # install dependencies from uv.lock
uv run pytest                # unit and integration tests (no network)
uv run pytest -m docker      # sandbox tests (need Docker and a local image)
uv run ruff check .          # lint
uv run ruff format --check . # format check
uv run mypy src              # type check (strict)
```

<div dir="rtl">

## مشاوره

برای مشاوره دربارهٔ utux و گردش‌کارهای پژوهشی ردپذیر: admin@utux.ir،
https://utux.ir.

## مجوز

Apache-2.0. [LICENSE](LICENSE) را ببینید.

</div>
