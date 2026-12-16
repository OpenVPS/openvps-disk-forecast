# openvps-disk-forecast

أداة بتاخد قراءة من مساحة كل قرص كل ما تشغّلها، وبعدها تتوقّع كل قرص هيمتلى إمتى على المعدل الحالي. يعني تعرف إن `/` هيوقف بعد 6 أيام قبل ما يوقف فعلاً. بايثون 3 بدون مكتبات.

Takes a disk usage reading each time you run it and forecasts when each disk will fill at the current rate, so you hear about the full disk days before it happens. Pure Python 3, no dependencies.

## التثبيت / Install

```bash
git clone https://github.com/OpenVPS/openvps-disk-forecast.git
cd openvps-disk-forecast
```

## الاستخدام / Usage

```bash
# 1) سجّل قراءة (حطها في cron كل ساعة)
python3 disk_forecast.py --sample --history /var/lib/disk-history.jsonl

# 2) شوف التوقعات
python3 disk_forecast.py --history /var/lib/disk-history.jsonl

# نبّه بدري: 30 يوم
python3 disk_forecast.py --history /var/lib/disk-history.jsonl --warn-days 30

# JSON
python3 disk_forecast.py --history /var/lib/disk-history.jsonl --json
```

مثال مخرجات / Example output:

```text
mount                 used       size   growth/day  days left  state
/                    94.0%   100.0 GB       1.0 GB        6.0  warning
/boot                99.0%     1.0 GB            -        0.0  full
/data                10.0%   500.0 GB            -          -  ok

WARNING: / fills in about 6.0 days at the current rate
FULL: /boot is at 99.0%
```

## الخيارات / Options

- `--sample`: يسجّل قراءة جديدة في ملف التاريخ / record one sample.
- `--history PATH`: ملف التاريخ (الافتراضي `disk-history.jsonl`) / history file.
- `--warn-days N`: ينبّه لو القرص هيتمتلى خلال N يوم (الافتراضي 14) / warning window.
- `--full-percent N`: يعتبر القرص ممتلي عند النسبة دي (الافتراضي 95) / full threshold.
- `--min-samples N`: أقل عدد قراءات قبل التوقع (الافتراضي 3) / samples needed.
- `--min-span-hours N`: أقل مدة بين أول وآخر قراءة (الافتراضي 1) / minimum span.
- `--mount PATH`: يخصّص قرص واحد بس، بيتكرر / only this mount, repeatable.
- `--fstypes`: أنواع الملفات اللي يتسجّلها (الافتراضي ext2,ext3,ext4,xfs,btrfs,zfs,vfat,overlay).
- `--mounts-file PATH`: جدول الماونتات (الافتراضي `/proc/mounts`).
- `--json`: مخرجات JSON / JSON output.

## أكواد الخروج / Exit codes

- `0`: مفيش قرص هيتمتلى في المدة المحددة / nothing projected to fill.
- `1`: قرص هيتمتلى قريب أو ممتلي أصلاً / a disk is filling soon or already full.
- `2`: ملف التاريخ مش مقروء أو مفيش قرص مطابق / history unreadable or nothing matched.

## كل ساعة من cron / Hourly from cron

```cron
0 * * * * cd /opt/openvps-disk-forecast && python3 disk_forecast.py --sample --history /var/lib/disk-history.jsonl
30 8 * * * cd /opt/openvps-disk-forecast && python3 disk_forecast.py --history /var/lib/disk-history.jsonl --warn-days 14
```

## إزاي بيحسب / How it works

كل سطر في ملف التاريخ قراءة: الوقت، نقطة التحميل، النوع، الإجمالي، المستخدم، الفاضي. الأداة بتجمع القراءات لكل قرص وبتعمل خط مستقيم (least squares) على الاستخدام بالنسبة للوقت، وبتقسم المساحة الفاضية على المعدل اليومي. لو الاستخدام بينزل (تنظيف) أو ثابت، مفيش توقع وبيقول `ok`. لو القراءات أقل من `--min-samples` أو المدة أقل من `--min-span-hours` بيقول `few-samples` أو `short-span` بدل ما يخمّن.

Each history line is one reading: time, mount point, fstype, total, used, free. The tool groups readings per mount, fits a straight line through used bytes against time (least squares) and divides the free space by the daily rate. If usage is flat or falling after a cleanup there is no forecast and the state is `ok`; with too few readings or too short a window it says `few-samples` or `short-span` instead of guessing.

بيقرا المساحة من نظام الملفات نفسه (`shutil.disk_usage`) مش من تحليل مخرجات `df`، وبيتخطى الأنظمة الوهمية زي `/proc` و`/sys`.

It reads usage from the filesystem itself (`shutil.disk_usage`) rather than parsing `df`, and skips pseudo filesystems such as `/proc` and `/sys`.

## الترخيص / License

MIT
