ImagesViewer
============

วิธีเปิดโปรแกรม
1. ดับเบิลคลิก launcher.bat
2. launcher จะเรียก updater.py เพื่อตรวจ GitHub release ล่าสุด
3. ถ้ามีเวอร์ชันใหม่ updater จะดาวน์โหลดไฟล์ .py หรือ .zip มาทับในโฟลเดอร์นี้
4. จากนั้นจะเปิด ImagesViewer.py

โครงสร้างไฟล์
- launcher.bat     ตัวที่ผู้ใช้ดับเบิลคลิก
- updater.py       เช็ค GitHub และอัปเดตไฟล์
- ImagesViewer.py  โปรแกรมหลัก
- config.json      ตั้งค่า repo, version และชื่อไฟล์อัปเดต
- icon.ico         ไอคอน placeholder
- README.txt       ไฟล์นี้

หมายเหตุ GitHub release
- แนะนำให้อัปโหลด asset ชื่อ ImagesViewer.py หรือ ImagesViewer.zip
- tag release ควรเป็นรูปแบบ v2.1.3, v2.1.4 เป็นต้น
- ถ้าใช้ zip ให้ zip ไฟล์ไว้ที่ root ของ zip เช่น ImagesViewer.py, config.json, README.txt
