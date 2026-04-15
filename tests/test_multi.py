import re, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sync.repositories import AlbumEntry

pattern = re.compile(r'^(?:cd|disc|disk|disco)\s*(\d+)$', re.IGNORECASE)
tests = ['CD1','CD2','Disc 1','Disc 2','Disk 2','disco 1','Normal Album','1979 - The Wall']
for t in tests:
    m = pattern.match(t)
    result = "Disk " + m.group(1) if m else "NO MATCH"
    print(f"{t:<30} -> {result}")

print("\nAlbumEntry test:")
e = AlbumEntry(source_folder="D:/source/Pink Floyd/The Wall/CD1", disk_suffix="Disk 1")
print(f"  source_folder = {e.source_folder}")
print(f"  disk_suffix   = {e.disk_suffix}")
print("\nAll OK")
