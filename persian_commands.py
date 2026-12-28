"""Map standalone Persian requests to the same guarded handlers as slash commands."""

import re

EXACT = {
    'شروع': '/start',
    'راهنما': '/help',
    'دستورات': '/help',
    'شناسه': '/id',
    'وضعیت': '/status',
    'وضعیت بات': '/status',
    'سلامت': '/health',
    'خطاها': '/errors',
    'لاگ': '/log',
    'تست ترجمه': '/diagnose',
    'خبر نمونه': '/sample',
    'بررسی منابع': '/check',
    'به روزرسانی بات': '/update',
    'حساب ها': '/accounts',
    'اکانت ها': '/accounts',
    'منابع': '/sources',
    'جاافتاده ها': '/missed',
    'نام ها': '/names',
    'پیشنهادها': '/suggestions',
    'استوری امروز': '/digeststory',
    'استوری اخیر': '/digeststory recent',
    'خلاصه امروز': '/digest',
    'صف': '/queue',
    'صف همه': '/queue all',
    'صف بررسی': '/queue review',
    'صف انتظار': '/queue pending',
    'صف ناموفق': '/queue failed',
    'صف رد شده': '/queue rejected',
    'صف مرتبط': '/queue relevance',
    'صف گروهی': '/queue grouped',
    'عکس': '/photo',
    'میز خبر': '/desk',
    'بازنویسی': '/desk',
    'کاور': '/cover',
    'مرور مطبوعات': '/press',
    'رتبه منابع': '/tier',
    'زیر نظر': '/watch',
}
WITH_ARGS = {
    'گرافیک': '/graphic',
    'کارت ورزشی': '/graphic',
    'روز بازی': '/matchday',
    'روز مسابقه': '/matchday',
    'مچ دی': '/matchday',
    'مچدی': '/matchday',
    'تیتر': '/title',
    'زیرتیتر': '/subtitle',
    'آرشیو': '/archive',
    'مرور مطبوعات': '/press',
    'رتبه منابع': '/tier',
    'زنجیره': '/chain',
    'منابع خبر': '/story',
    'ادغام': '/merge',
    'تلاش مجدد': '/retry',
}
LETTERS = str.maketrans('يك‌', 'یک ')


def resolve(text):
    head = text.removeprefix('/')
    if not head or not '\u0600' <= head[0] <= '\u06ff':
        return text
    normalized = head.translate(LETTERS)
    exact = EXACT.get(' '.join(normalized.split()))
    if exact:
        return exact
    for name, cmd in WITH_ARGS.items():
        match = re.match(name.replace(' ', r'[ \t]+') + r'(?=\s|$)', normalized)
        if match:
            return (cmd + ' ' + head[match.end() :].strip()).rstrip()
    return text
