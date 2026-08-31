# SABRE app mein scan logging jodna — 4 steps

Server live hai: **https://dsv-41tx.onrender.com**
`scan_log_service.dart` mein URL aur device token already bhare hue hain.

---

## Step 1 — file copy karein

```bash
cp ~/Desktop/sabre-server/scan_log_service.dart "/Users/admin/Desktop/SABRE 1 DSV/lib/services/"
```

## Step 2 — `pubspec.yaml` mein `http` add karein

`dependencies:` ke andar (baaki sab already maujood hai — `sqflite`, `path`,
`uuid`, `crypto`):

```yaml
  http: ^1.2.0
```

Phir:

```bash
cd "/Users/admin/Desktop/SABRE 1 DSV" && flutter pub get
```

## Step 3 — `face_match_screen.dart` mein hook lagayein

### 3a. Imports (file ke top par, baaki imports ke saath)

```dart
import 'package:crypto/crypto.dart';
import '../services/auth_service.dart';
import '../services/license_service.dart';
import '../services/scan_log_service.dart';
```

> `auth_service` aur `license_service` pehle se import ho sakte hain — dohराने
> ki zaroorat nahi, analyzer bata dega.

### 3b. Ek helper method class ke andar daalein

`_runAnalysis` ke theek pehle:

```dart
  /// Scan ka audit log server par bhejta hai (offline queue ke through).
  /// Ye kabhi throw nahi karta — logging ki wajah se scan flow rukna nahi
  /// chahiye.
  Future<void> _logScan({
    required File file,
    required int facesDetected,
    String? matchedPhotoId,
    String? matchedTitle,
    double? matchPercent,
    String? matchTier,
    String? notes,
  }) async {
    try {
      // Image khud nahi bhejte — sirf uska hash. Isse audit mein prove ho jaata
      // hai ki kaunsi image scan hui thi, bina biometric image server par bheje.
      String? hash;
      try {
        hash = sha256.convert(await file.readAsBytes()).toString();
      } catch (_) {
        hash = null; // file gayab ho gayi — log phir bhi bhej dete hain
      }

      final user = AuthService.instance.currentUser;
      await ScanLogService.instance.record(
        deviceId: await LicenseService.instance.deviceId(),
        operatorEmail: user?.email ?? 'unknown',
        operatorRole: user?.role ?? 'unknown',
        facesDetected: facesDetected,
        scanImageSha256: hash,
        matchedPhotoId: matchedPhotoId,
        matchedTitle: matchedTitle,
        matchPercent: matchPercent,
        matchTier: matchTier,
        notes: notes,
      );
    } catch (e) {
      debugPrint('_logScan failed: $e');
    }
  }
```

### 3c. `_runAnalysis` ke teeno raaste par call lagayein

**(i) Match mila / analysis chala** — `_notifyScanComplete(analysis);` ke turant baad:

```dart
      final best = analysis.isEmpty ? null : analysis.faces.first.best;
      await _logScan(
        file: file,
        facesDetected: analysis.faceCount,
        matchedPhotoId: best?.photoId,
        matchedTitle: best?.title,
        matchPercent: best?.percent,
        matchTier: best?.tier.name,
      );
```

**(ii) `on NoFaceException` block ke andar**, `setState` ke baad:

```dart
      await _logScan(file: file, facesDetected: 0, notes: 'no_face');
```

**(iii) `on FaceQualityException catch (e)` block ke andar**, `setState` ke baad:

```dart
      await _logScan(file: file, facesDetected: 0, notes: 'quality: ${e.message}');
```

> (ii) aur (iii) bhi log karna zaroori hai — audit ke liye ye jaanna ki
> "operator ne scan kiya par face nahi mila" utna hi kaam ka hai jitna match.

## Step 4 — pending logs bhejne ke liye flush

`login_screen.dart` ke `_login()` mein, `completeLogin` ke baad:

```dart
      ScanLogService.instance.flush();
```

Isse login hote hi jo logs offline pade the, chale jaate hain.

---

## Test kaise karein

```bash
cd "/Users/admin/Desktop/SABRE 1 DSV" && flutter run
```

App mein ek face scan karein, phir:

```bash
curl -s "https://dsv-41tx.onrender.com/v1/scan-logs?limit=5" \
  -H "Authorization: Bearer admin_DIqihGRSzLpLuetc1oJZ4d3Sy8YeKz_s"
```

User-wise ginti:

```bash
curl -s "https://dsv-41tx.onrender.com/v1/scan-logs/summary" \
  -H "Authorization: Bearer admin_DIqihGRSzLpLuetc1oJZ4d3Sy8YeKz_s"
```

Console mein `ScanLogService: 1 logs synced` dikhega. Network na ho to
`ScanLogService.flush deferred: ...` aayega — log phone par ruka rehta hai aur
agli baar chala jaata hai.

---

## Dhyan dene wali baat

Abhi login ke accounts fixed hain (`user@sabre.com` sabke liye ek hi hai), to
log mein sirf role dikhega — **kaunsa aadmi tha ye nahi**. Isliye `device_id`
bhi log hota hai, jisse phone se pata chal jaata hai. Banda-wise chahiye to har
operator ka apna account banana padega.
