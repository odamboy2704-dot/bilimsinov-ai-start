# BilimSinov AI

Flask va Google Gemini (`google-genai`) asosidagi onlayn sinov va AI baholash platformasi.

## Asosiy imkoniyatlar
- Admin panel (`ADMIN_PASS`, `ADMIN_TOKEN`) orqali bo‘limlar va masalalar (matn + rasm) qo‘shish.
- **Sinovni to‘xtatish / boshlash** bosilganda qaysi bo‘lim/sinovni to‘xtatish yoki ochish kerakligini tanlash (faqat tanlangan bo‘lim holati o‘zgaradi, keyingi sinovlarga ta’sir qilmaydi).
- O‘quvchi rejimida tanlangan bo‘lim holati (`is_open`) tekshiriladi.
- Natijalarni ball bo‘yicha ko‘rish va PDF hisobot yuklash.

## Environment variables (Render)
- `GEMINI_API_KEY` — Google AI Studio API kaliti
- `ADMIN_PASS` — Admin paroli (masalan: `Matematik20`)
- `ADMIN_TOKEN` — Admin token (paroldan farqli maxfiy satr)
- `SECRET_KEY` — Flask sessiya kaliti (ixtiyoriy)
