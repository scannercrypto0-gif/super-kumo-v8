# عزيز، جهّز ويندوز لأول دورة ATLAS

**لو بتجهز للفتحة المحددة اليوم 30 نوفمبر، استخدم [ملحق 13:30 الرياض](SLOT-20261130-AR.md).** الخطوات التالية تخص بدائل ديسمبر فقط.

**جهّز لحد خطوة 2 الآن.** خطوات الجمع والبحث ليك أنت، بعد اختيارك للموعد وقرار `GO` على #348. الموعدان مقترحان. `2026-12-01` يعني غدًا 06:45 صباحًا بالرياض، و`2026-12-02` يعني بعده بيوم في نفس الساعة. في الحالتين لازم الملتقط يتصل **قبل 03:00 صباحًا بالرياض**. الليلة ممكنة لو التجهيز واتخاذ القرار حصلوا بدري، لكن جاهزية جهازك لسه غير مثبتة. قرار `GO/NO-GO` النهائي الليلة **22:00 الرياض**. لو فات الموعد اختَر البديل بتفويض وسياسة وبصمة جديدة.

### 0. افحص الجهاز

افتح **PowerShell** والصق البلوك ده:

~~~powershell
$existing = 'C:\Users\dell\Documents\ATLAS-Launch-f1a0f3fc'
Test-Path -LiteralPath $existing -PathType Container
Test-Path -LiteralPath 'E:\' -PathType Container
git -C $existing rev-parse --is-inside-work-tree
py -3.12 --version
~~~

المفروض تشوف `True` مرتين، ثم `true`، ثم `Python 3.12.x`. لو المسار الأول غلط، صحّح قيمة `$existing` لمجلد ATLAS اللي عندك وأعد الفحص. لو القرص أو Git أو Python مش موجود، قف وابعت السطر اللي فشل.

### 1. نزّل ملفات الدليل

في نفس النافذة الصق:

~~~powershell
$guide = Join-Path $env:USERPROFILE 'Documents\ATLAS-First-Close-Guide'
git -C $existing fetch --no-tags origin codex/atlas-first-close-windows-handoff
if ($LASTEXITCODE -ne 0) { throw 'GUIDE_FETCH_FAILED' }
git -C $existing worktree add --detach $guide 244b4e0ab1a838461146051ee1d427a04e5ed1d3
if ($LASTEXITCODE -ne 0) { throw 'GUIDE_CHECKOUT_FAILED' }
Set-Location -LiteralPath (Join-Path $guide 'docs\research\forward-first-close-windows')
Get-ChildItem -Name
~~~

المفروض تشوف `prepare_first_close.ps1` و`invoke_first_close.ps1` وملفين Python. لو حصل خطأ أو طلب Git بيانات دخول، قف وابعت أول رسالة خطأ.

### 2. جهّز الإصدار للموعد اللي اخترته

~~~powershell
$sha = 'c052f3b5a6371343dbcf3043dc9dfc8ed4210657'
$date = (Read-Host 'Enter your approved date: 2026-12-01 or 2026-12-02').Trim()
if ($date -notin @('2026-12-01','2026-12-02')) { throw 'SELECTED_DATE_REQUIRED' }
$root = 'E:\ATLAS\ForwardFirstClose-' + $date.Replace('-', '')
& .\prepare_first_close.ps1 -ReleaseSha $sha -Date $date -Existing $existing
~~~

ده بيجهّز النسخة والتبعيات وبيطبع `PINNED_DEPENDENCY_BYTES_VERIFIED` ثم `FIRST_CLOSE_PREPARED`. لو الرسالتين ظهروا ابعت `FIRST_CLOSE_PREPARED` والتاريخ على #348. لو خطأ أو طلب دخول، قف وابعت أول رسالة. لو لسه ما اخترتش تاريخ، قف عند خطوة 1.

### 3. بعد GO، ابدأ الجمع قبل 03:00 الرياض

~~~powershell
& .\invoke_first_close.ps1 -Mode Capture -ReleaseSha $sha -Date $date
~~~

ده بيفتح ملتقط WebSocket لبيانات السوق العامة. طبيعي نافذة الجمع تفضل شغّالة. سيبها مفتوحة والجهاز على الشاحن ومن غير Sleep. افتح **نافذة PowerShell تانية** والصق:

~~~powershell
Set-Location -LiteralPath (Join-Path $env:USERPROFILE 'Documents\ATLAS-First-Close-Guide\docs\research\forward-first-close-windows')
$sha = 'c052f3b5a6371343dbcf3043dc9dfc8ed4210657'
$date = (Read-Host 'Enter the same approved date').Trim()
if ($date -notin @('2026-12-01','2026-12-02')) { throw 'SELECTED_DATE_REQUIRED' }
$root = 'E:\ATLAS\ForwardFirstClose-' + $date.Replace('-', '')
py -3.12 -B .\read_first_close_source.py $root $date
~~~

قبل 03:00 دور على `SERVICE_START` مع `rest_recovery=disabled` و`CONNECTED`. من 03:01 راجع إن `first_witness` ظهر للدقيقة اللي فتحت 03:00 وإن `contiguous_from_start` يساوي `true` و`open_gaps` يساوي `0`. لو مفيش اتصال قبل 03:00، أو ظهر نقص أو انقطاع غير محلول، وقف محاولة الإغلاق وبلّغ.

### 4. جهّز ملف السياسة وبصمته

جهّز المرجعين دول قبل ما تلصق الأمر:

- **الحقوق:** رابط أو رقم سجل القرار المعتمد اللي بيسمح باستخدام Binance Spot WebSocket العام لـBTCUSDT في البحث للموعد ده. خده من المنسق من نص اعتماد عزيز المسجل أو من الرابط المعتمد على GitHub. لو مفيش سجل يطابق المصدر والموعد، اطلبه من المنسق.
- **الحيازة:** رقم أو رابط سجل الحيازة المحلي للملتقط ده. سجّل على جهازك مسار قاعدة `source\market-feed.sqlite` تحت `$root`، والتاريخ و`run_id` و`producer_code_sha256` من خطوة 3، ومَن جهّز وشغّل الملتقط. اعتمد سجل الحيازة وخد رقمه أو مساره المحلي للملف. ابعت للمنسق تأكيد الجاهزية من غير نشر سجل الحيازة الخاص.

~~~powershell
py -3.12 -B .\first_close_policy.py $root $date
if ($LASTEXITCODE -ne 0) { throw 'FIRST_CLOSE_POLICY_BUILD_FAILED' }
certutil.exe -hashfile (Join-Path $root 'first-close-policy.json') SHA256
~~~

المفروض يظهر `LOCAL_POLICY_SHA256` و`CONFIG_SHA256`. طابق البصمة مع البصمة اللي اتثبتت واعتمدت في سجل مستقل عن ملف السياسة. لو اعتماده لسه ناقص أو البصمتين مختلفتين، قف وبلّغ.

### 5. شغّل أمر البحث مرة واحدة الساعة 06:44 الرياض

لو كل الشروط فوق اتحققت، في النافذة التانية الصق:

~~~powershell
$pin = (Read-Host 'Paste the independently approved policy SHA-256').Trim().ToLowerInvariant()
& .\invoke_first_close.ps1 -Mode Research -ReleaseSha $sha -Date $date -PolicySha256 $pin
~~~

بعد 06:45 بقليل، المتوقع `FORWARD_FIRST_CLOSE_VERIFIED` مع Secretary `WAIT_AUTHENTICATED_PARENTS_AND_RESEARCH_REVIEW` و`orders=0`. ابعت سطر النتيجة الأصلي على #348. لو ظهر خطأ ابعت أوله، ولو الفتحة فاتت ابعت `FIRST_CLOSE_SLOT_MISSED` والتاريخ. المحاولة مرة واحدة. بعد الانتهاء أو الإلغاء، أوقف نافذة الجمع بـCtrl+C.
