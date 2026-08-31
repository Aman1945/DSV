"""_force_ipv4 ka test — asli Neon host par."""
import ipaddress, os, sys
from urllib.parse import parse_qsl, urlparse

os.environ["DATABASE_URL"] = "sqlite:///throwaway.db"
import db

HOST = "ep-autumn-tooth-b3r9dbn6-pooler.c-4.ap-southeast-1.aws.neon.tech"
ok = True

def check(name, cond, extra=""):
    global ok
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  -> {extra}"))
    ok = ok and cond

# 1. Neon URL par hostaddr add hona chahiye, aur wo valid IPv4 ho
url = f"postgresql+psycopg://u:p@{HOST}/neondb?sslmode=require&channel_binding=require"
out = db._force_ipv4(url)
q = dict(parse_qsl(urlparse(out).query))
check("hostaddr add hua", "hostaddr" in q, out)
if "hostaddr" in q:
    try:
        addr = ipaddress.ip_address(q["hostaddr"])
        check("hostaddr IPv4 hai", addr.version == 4, q["hostaddr"])
    except ValueError as e:
        check("hostaddr valid IP hai", False, str(e))

# 2. host, user, password, dbname sab bache rahein (SNI routing ke liye zaroori)
p = urlparse(out)
check("host waisa hi hai", p.hostname == HOST, str(p.hostname))
check("username bacha", p.username == "u", str(p.username))
check("password bacha", p.password == "p", str(p.password))
check("dbname bacha", p.path == "/neondb", p.path)
check("sslmode bacha", q.get("sslmode") == "require", str(q))
check("channel_binding bacha", q.get("channel_binding") == "require", str(q))

# 3. sqlite ko chhoona nahi chahiye
check("sqlite untouched", db._force_ipv4("sqlite:///x.db") == "sqlite:///x.db")

# 4. jo host resolve na ho, URL waisa hi rahe
bad = "postgresql+psycopg://u:p@nope.invalid.example/db"
check("bad host par no crash", db._force_ipv4(bad) == bad)

# 5. hostaddr already ho to dobara na lage
already = f"postgresql+psycopg://u:p@{HOST}/db?hostaddr=1.2.3.4"
check("existing hostaddr respected", "1.2.3.4" in db._force_ipv4(already))


# 6. Neon par `options` KABHI nahi jodna chahiye — SNI ke saath conflict karta
#    hai: "Inconsistent project name inferred from SNI ... and project option"
out2 = db._force_ipv4(f"postgresql+psycopg://u:p@{HOST}/neondb?sslmode=require")
q2 = dict(parse_qsl(urlparse(out2).query))
check("neon par options nahi juda", "options" not in q2, str(q2))

# 7. non-Neon host par bhi options nahi
out3 = db._force_ipv4("postgresql+psycopg://u:p@localhost/db")
q3 = dict(parse_qsl(urlparse(out3).query))
check("non-neon par options nahi", "options" not in q3, str(q3))

print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
