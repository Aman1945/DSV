// Ise SABRE app mein `lib/services/scan_log_service.dart` par rakhein.
//
// Kaam: har face scan ka log pehle LOCAL SQLite mein likhta hai (offline-first),
// phir jab network mile tab server par bhej deta hai. Field mein network nahi
// hota, isliye log kabhi khoyega nahi.
//
// pubspec.yaml mein chahiye: http, sqflite, path, uuid  (uuid already hai)

import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:path/path.dart' as p;
import 'package:sqflite/sqflite.dart';
import 'package:uuid/uuid.dart';

class ScanLogService {
  ScanLogService._();
  static final ScanLogService instance = ScanLogService._();

  // ── Config ── apne server ka URL aur is device ka token daalein.
  static const String baseUrl = 'https://dsv-41tx.onrender.com';
  static const String deviceToken =
      'dev_phone1_NAJlpTl3gRs3R8fLhnpYPC11MAlHGmJx';
  static const String appVersion = '1.0.0';

  static const _uuid = Uuid();
  Database? _db;
  bool _flushing = false;

  Future<Database> _database() async {
    if (_db != null) return _db!;
    final dir = await getDatabasesPath();
    _db = await openDatabase(
      p.join(dir, 'sabre_scan_logs.db'),
      version: 1,
      onCreate: (db, _) async {
        await db.execute('''
          CREATE TABLE scan_logs (
            client_log_id TEXT PRIMARY KEY,
            payload       TEXT NOT NULL,
            synced        INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL
          )
        ''');
        await db.execute(
          'CREATE INDEX idx_scan_logs_pending ON scan_logs(synced, created_at)',
        );
      },
    );
    return _db!;
  }

  /// Scan ke turant baad call karein. Ye kabhi throw nahi karta — logging ki
  /// wajah se scan flow rukna nahi chahiye.
  Future<void> record({
    required String deviceId,
    required String operatorEmail,
    required String operatorRole,
    required int facesDetected,
    String? scanImageSha256,
    String? matchedPhotoId,
    String? matchedTitle,
    double? matchPercent,
    String? matchTier,
    String? notes,
  }) async {
    try {
      final id = _uuid.v4();
      final payload = <String, dynamic>{
        'client_log_id': id,
        'device_id': deviceId,
        'operator_email': operatorEmail,
        'operator_role': operatorRole,
        'scanned_at': DateTime.now().toUtc().toIso8601String(),
        'faces_detected': facesDetected,
        'scan_image_sha256': scanImageSha256,
        'matched_photo_id': matchedPhotoId,
        'matched_title': matchedTitle,
        'match_percent': matchPercent,
        'match_tier': matchTier,
        'app_version': appVersion,
        'notes': notes,
      };

      final db = await _database();
      await db.insert('scan_logs', {
        'client_log_id': id,
        'payload': jsonEncode(payload),
        'synced': 0,
        'created_at': DateTime.now().toUtc().toIso8601String(),
      });

      // Background mein bhejne ki koshish — await nahi karte.
      flush();
    } catch (e) {
      debugPrint('ScanLogService.record failed: $e');
    }
  }

  /// Pending logs server par bhejta hai. Network na ho to chup-chaap chhod deta
  /// hai — agli baar phir koshish hogi.
  Future<void> flush({int batchSize = 50}) async {
    if (_flushing) return;
    _flushing = true;
    try {
      final db = await _database();
      final rows = await db.query(
        'scan_logs',
        where: 'synced = 0',
        orderBy: 'created_at ASC',
        limit: batchSize,
      );
      if (rows.isEmpty) return;

      final payloads = rows
          .map((r) => jsonDecode(r['payload'] as String) as Map<String, dynamic>)
          .toList();

      final res = await http
          .post(
            Uri.parse('$baseUrl/v1/scan-logs'),
            headers: {
              'Content-Type': 'application/json',
              'Authorization': 'Bearer $deviceToken',
            },
            body: jsonEncode(payloads),
          )
          .timeout(const Duration(seconds: 20));

      // 200 = accept hua. Server duplicate ko bhi 200 deta hai, isliye
      // dobara bhejne se kuch bigadta nahi.
      if (res.statusCode == 200) {
        final ids = rows.map((r) => r['client_log_id'] as String).toList();
        final marks = List.filled(ids.length, '?').join(',');
        await db.rawUpdate(
          'UPDATE scan_logs SET synced = 1 WHERE client_log_id IN ($marks)',
          ids,
        );
        debugPrint('ScanLogService: ${ids.length} logs synced');
      } else if (res.statusCode == 401 || res.statusCode == 403) {
        // Token galat hai — retry karne ka faayda nahi, admin ko theek karna hai.
        debugPrint('ScanLogService: auth failed (${res.statusCode})');
      } else {
        debugPrint('ScanLogService: server ${res.statusCode} — will retry');
      }
    } catch (e) {
      // Network down / timeout — normal hai, agli baar bhej denge.
      debugPrint('ScanLogService.flush deferred: $e');
    } finally {
      _flushing = false;
    }
  }

  /// Kitne log ab tak bheje nahi gaye (admin diagnostics ke liye).
  Future<int> pendingCount() async {
    final db = await _database();
    final r = await db.rawQuery('SELECT COUNT(*) c FROM scan_logs WHERE synced = 0');
    return Sqflite.firstIntValue(r) ?? 0;
  }

  /// Purane synced logs hata do (device bharne se bachane ke liye).
  Future<int> pruneSynced({Duration olderThan = const Duration(days: 30)}) async {
    final db = await _database();
    final cutoff = DateTime.now().toUtc().subtract(olderThan).toIso8601String();
    return db.delete(
      'scan_logs',
      where: 'synced = 1 AND created_at < ?',
      whereArgs: [cutoff],
    );
  }
}
