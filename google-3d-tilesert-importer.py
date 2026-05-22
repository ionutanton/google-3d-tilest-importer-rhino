#! python3
# Google Earth 3D Tiles downloader for Rhino
# ARCHITECTURE: 3-Pass System (33% Search, 33% Download, 34% Import)
# LOGGING: Exhaustive tracking to g3dt-rhino_log.txt

import Rhino
import System
import Eto.Drawing as drawing
import Eto.Forms as forms
import threading
import os
import tempfile
import scriptcontext as sc
import urllib.request
import urllib.parse
import urllib.error
import json
import struct
import math
import hashlib
import concurrent.futures
import heapq
import itertools
import time
from System import Action

# ---------------------------------------------------------------------------
# JURNALIZARE EXHAUSTIVĂ (THREAD-SAFE FILE LOGGER)
# ---------------------------------------------------------------------------
class ExhaustiveLogger:
    def __init__(self, filepath):
        self.filepath = filepath
        self.lock = threading.Lock()
        with open(self.filepath, 'w', encoding='utf-8') as f:
            f.write("=== GOOGLE EARTH 3D TILES EXHAUSTIVE LOG ===\n")
            f.write("Inițializare sistem de jurnalizare...\n\n")

    def log(self, msg):
        with self.lock:
            with open(self.filepath, 'a', encoding='utf-8') as f:
                f.write(msg + "\n")

# ---------------------------------------------------------------------------
# WGS-84 ellipsoid constants
# ---------------------------------------------------------------------------
_WGS84_RADII_SQUARED = (
    6378137.0 ** 2,
    6378137.0 ** 2,
    6356752.3142451793 ** 2,
)

def from_geographic(lat_deg, lon_deg, height=0.0):
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    cl  = math.cos(lat)
    rs  = _WGS84_RADII_SQUARED

    sN = [cl * math.cos(lon), cl * math.sin(lon), math.sin(lat)]
    length = math.sqrt(sN[0]**2 + sN[1]**2 + sN[2]**2)
    sN = [v / length for v in sN]

    sK = [rs[0]*sN[0], rs[1]*sN[1], rs[2]*sN[2]]
    gamma = math.sqrt(sN[0]*sK[0] + sN[1]*sK[1] + sN[2]*sK[2])
    sK = [v / gamma for v in sK]

    return Rhino.Geometry.Point3d(
        sK[0] + height * sN[0],
        sK[1] + height * sN[1],
        sK[2] + height * sN[2]
    )

def build_ecef_to_local(lat_deg, lon_deg):
    center = from_geographic(lat_deg, lon_deg, 0.0)
    cx, cy, cz = center.X, center.Y, center.Z

    lat_geocentric = math.atan2(cz, math.sqrt(cx*cx + cy*cy))
    rot_x_angle    = lat_geocentric - math.pi / 2.0
    rot_z_angle    = math.radians(-90.0 - lon_deg)

    Rx = Rhino.Geometry.Transform.Rotation(
        rot_x_angle, Rhino.Geometry.Vector3d.XAxis, Rhino.Geometry.Point3d.Origin)
    Rz = Rhino.Geometry.Transform.Rotation(
        rot_z_angle, Rhino.Geometry.Vector3d.ZAxis, Rhino.Geometry.Point3d.Origin)
    T  = Rhino.Geometry.Transform.Translation(-cx, -cy, -cz)

    return Rx * Rz * T

def matrix_from_3dtiles_transform(t):
    xf = Rhino.Geometry.Transform()
    xf.M00 = t[0];  xf.M01 = t[4];  xf.M02 = t[8];  xf.M03 = t[12]
    xf.M10 = t[1];  xf.M11 = t[5];  xf.M12 = t[9];  xf.M13 = t[13]
    xf.M20 = t[2];  xf.M21 = t[6];  xf.M22 = t[10]; xf.M23 = t[14]
    xf.M30 = t[3];  xf.M31 = t[7];  xf.M32 = t[11]; xf.M33 = t[15]
    return xf

def transform_point_by_matrix(pt, xform):
    """
    Transformare explicită punct 3D Tiles.
    Compatibilă Cesium/Google Earth tiles.
    """

    if not xform:
        return pt

    x = pt.X
    y = pt.Y
    z = pt.Z

    rx = xform.M00*x + xform.M01*y + xform.M02*z + xform.M03
    ry = xform.M10*x + xform.M11*y + xform.M12*z + xform.M13
    rz = xform.M20*x + xform.M21*y + xform.M22*z + xform.M23
    rw = xform.M30*x + xform.M31*y + xform.M32*z + xform.M33

    if abs(rw) > 1e-9:
        rx /= rw
        ry /= rw
        rz /= rw

    return Rhino.Geometry.Point3d(rx, ry, rz)

def transform_vector_by_matrix(vec, xform):
    """
    Transformare vector fără componenta de translație.
    IMPORTANT pentru OBB axis vectors.
    """

    if not xform:
        return vec

    x = vec.X
    y = vec.Y
    z = vec.Z

    rx = xform.M00*x + xform.M01*y + xform.M02*z
    ry = xform.M10*x + xform.M11*y + xform.M12*z
    rz = xform.M20*x + xform.M21*y + xform.M22*z

    return Rhino.Geometry.Vector3d(rx, ry, rz)

def extract_glb_rtc(glb_data):
    if len(glb_data) < 20: return None
    magic = glb_data[:4]
    if magic != b'glTF': return None
    
    chunk0_len  = struct.unpack_from('<I', glb_data, 12)[0]
    chunk0_type = struct.unpack_from('<I', glb_data, 16)[0]
    if chunk0_type != 0x4E4F534A: return None
    
    try:
        gltf_json = json.loads(glb_data[20: 20 + chunk0_len].decode('utf-8'))
        ext = gltf_json.get('extensions', {})
        if 'CESIUM_RTC' in ext: return ext['CESIUM_RTC'].get('center')
    except Exception: pass
    return None

def strip_b3dm(data):
    if len(data) < 28: return data, None
    _, _, _, ft_json_len, ft_bin_len, bt_json_len, bt_bin_len = struct.unpack_from('<4sIIIIII', data, 0)
    
    rtc_center = None
    if ft_json_len > 0:
        try:
            ft = json.loads(data[28: 28 + ft_json_len].decode('utf-8'))
            rtc_center = ft.get('RTC_CENTER')
        except Exception: pass
    glb_start = 28 + ft_json_len + ft_bin_len + bt_json_len + bt_bin_len
    return data[glb_start:], rtc_center

def make_url_auth(url, api_key, session_token):
    parsed = urllib.parse.urlparse(url)
    q = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    q['key'] = [api_key]
    if session_token: q['session'] = [session_token]
    new_q = urllib.parse.urlencode(q, doseq=True)
    return urllib.parse.urlunparse(parsed._replace(query=new_q))

def extract_session_token(uri_with_query):
    parsed = urllib.parse.urlparse(uri_with_query)
    q = urllib.parse.parse_qs(parsed.query)
    tokens = q.get('session')
    return tokens[0] if tokens else None

# ---------------------------------------------------------------------------
# GLB MASTER RE-PACKER
# ---------------------------------------------------------------------------
def process_and_repack_glb(glb_path, tile_count, offset_xyz):
    try:
        with open(glb_path, 'rb') as f: raw = f.read()
        if len(raw) < 20 or raw[:4] != b'glTF': return False

        c0_len, c0_type = struct.unpack_from('<II', raw, 12)
        if c0_type != 0x4E4F534A: return False

        json_start = 20
        json_end = 20 + c0_len
        gltf = json.loads(raw[json_start:json_end].decode('utf-8'))

        offset = json_end
        bin_start = None
        bin_len = None
        while offset + 8 <= len(raw):
            c_len, c_type = struct.unpack_from('<II', raw, offset)
            if c_type == 0x004E4942: 
                bin_start = offset + 8; bin_len = c_len
                break
            offset += 8 + c_len

        if not bin_start: return False
        bin_data = bytearray(raw[bin_start:bin_start + bin_len])

        if offset_xyz:
            dx, dy, dz = offset_xyz
            accessors = gltf.get('accessors', [])
            buffer_views = gltf.get('bufferViews', [])
            pos_acc_indices = set()
            for mesh in gltf.get('meshes', []):
                for prim in mesh.get('primitives', []):
                    if 'attributes' in prim and 'POSITION' in prim['attributes']:
                        pos_acc_indices.add(prim['attributes']['POSITION'])

            for acc_idx in pos_acc_indices:
                if acc_idx >= len(accessors): continue
                acc = accessors[acc_idx]
                bv_idx = acc.get('bufferView')
                if bv_idx is None or bv_idx >= len(buffer_views): continue
                bv = buffer_views[bv_idx]
                bv_offset = bv.get('byteOffset', 0)
                acc_offset = acc.get('byteOffset', 0)
                stride = bv.get('byteStride', 12)
                count = acc.get('count', 0)
                byte_start = bv_offset + acc_offset
                if byte_start + count * stride > len(bin_data): continue
                for i in range(count):
                    pos = byte_start + i * stride
                    x, y, z = struct.unpack_from('<fff', bin_data, pos)
                    struct.pack_into('<fff', bin_data, pos, x - dx, y - dy, z - dz)

        if 'materials' in gltf:
            for i, m in enumerate(gltf['materials']): m['name'] = f"T{tile_count:04d}_M{i}"
        if 'images' in gltf:
            for i, img in enumerate(gltf['images']): img['name'] = f"T{tile_count:04d}_I{i}"
        if 'meshes' in gltf:
            for i, m in enumerate(gltf['meshes']): m['name'] = f"T{tile_count:04d}_Mesh{i}"

        if 'extensions' in gltf and 'CESIUM_RTC' in gltf['extensions']:
            del gltf['extensions']['CESIUM_RTC']
            if not gltf['extensions']:
                del gltf['extensions']
        
        if 'extensionsUsed' in gltf and 'CESIUM_RTC' in gltf['extensionsUsed']:
            gltf['extensionsUsed'].remove('CESIUM_RTC')
            if not gltf['extensionsUsed']:
                del gltf['extensionsUsed']

        new_json_bytes = json.dumps(gltf, separators=(',', ':')).encode('utf-8')
        pad_len = (4 - (len(new_json_bytes) % 4)) % 4
        new_json_bytes += b' ' * pad_len
        new_c0_len = len(new_json_bytes)
        new_total_len = 12 + 8 + new_c0_len + 8 + len(bin_data)

        with open(glb_path, 'wb') as f:
            f.write(struct.pack('<4sII', b'glTF', 2, new_total_len)) 
            f.write(struct.pack('<II', new_c0_len, 0x4E4F534A)) 
            f.write(new_json_bytes)
            f.write(struct.pack('<II', len(bin_data), 0x004E4942)) 
            f.write(bin_data)

        return True
    except Exception: return False

# ---------------------------------------------------------------------------
# Robust Download Engine
# ---------------------------------------------------------------------------
def fetch_url(url, cache_dir, max_retries=3):
    parsed = urllib.parse.urlparse(url)
    q = urllib.parse.parse_qs(parsed.query)
    q.pop('session', None); q.pop('key', None)
    clean_query = urllib.parse.urlencode(q, doseq=True)
    clean_url = urllib.parse.urlunparse(parsed._replace(query=clean_query))

    url_hash   = hashlib.md5(clean_url.encode('utf-8')).hexdigest()
    ext        = ".json" if ".json" in url.split('?')[0].lower() else ".bin"
    cache_path = os.path.join(cache_dir, url_hash + ext)

    if os.path.exists(cache_path):
        with open(cache_path, 'rb') as f:
            return f.read(), True, url

    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Rhino3DTiles/2.0"})
            with urllib.request.urlopen(req, timeout=10) as resp: data = resp.read()
            with open(cache_path, 'wb') as f: f.write(data)
            return data, False, url
        except urllib.error.HTTPError as e:
            if e.code == 404: return None, False, url 
            if e.code in (429, 500, 502, 503, 504): 
                if attempt < max_retries - 1:
                    time.sleep(0.5 * (2 ** attempt)) 
                    continue
            return None, False, url 
        except Exception:
            if attempt < max_retries - 1:
                time.sleep(0.5 * (2 ** attempt))
                continue
            return None, False, url

# ---------------------------------------------------------------------------
# Target Location (Exhaustive Math for Tier 0 and Tier 1)
# ---------------------------------------------------------------------------
class TargetLocation:
    def __init__(self, lat, lon, radius, logger):
        self.logger = logger
        self.lat_rad = math.radians(lat)
        self.lon_rad = math.radians(lon)
        self.center_ecef = from_geographic(lat, lon, 50.0) 
        self.d_rad = (radius / 6371000.0) * 1.5 
        self.safe_radius = radius 

        self.processed_tiles = 0
        self.cached_tiles = 0
        self.discarded_tiles = 0

        self.logger.log(f"=== ZONĂ DE CĂUTARE INIȚIALIZATĂ ===")
        self.logger.log(f" -> Lat: {lat} (Rad: {self.lat_rad}) | Lon: {lon} (Rad: {self.lon_rad})")
        self.logger.log(f" -> Rază căutare: {self.safe_radius}m")
        self.logger.log(f" -> Center ECEF: {self.center_ecef.X:.2f}, {self.center_ecef.Y:.2f}, {self.center_ecef.Z:.2f}\n")


    def evaluate_node(self, bv, transform, node_url):
        """
        Returnează:
            0 = Tier0 (contains)
            1 = Tier1 (overlap)
        -1 = reject
        """

        self.processed_tiles += 1

        if not bv:
            self.discarded_tiles += 1
            return 1

        self.logger.log(f"[EVALUARE] URL Complet: {node_url}")

        # ----------------------------------------------------------------------
        # REGION
        # ----------------------------------------------------------------------
        if "region" in bv:

            w, s, e, n, minH, maxH = bv["region"]

            self.logger.log(
                f" * Tip: REGION | "
                f"West:{w:.4f}, East:{e:.4f}, "
                f"South:{s:.4f}, North:{n:.4f}"
            )

            contains = (w <= self.lon_rad <= e) and (s <= self.lat_rad <= n)

            self.logger.log(f"   -> Contains (Tier 0)? = {contains}")

            if contains:
                return 0

            is_outside = (
                (w > self.lon_rad + self.d_rad)
                or (self.lon_rad - self.d_rad > e)
                or (s > self.lat_rad + self.d_rad)
                or (self.lat_rad - self.d_rad > n)
            )

            overlaps = not is_outside

            self.logger.log(f"   -> Overlaps (Tier 1)? = {overlaps}")

            if overlaps:
                return 1

            self.discarded_tiles += 1
            return -1

        # ----------------------------------------------------------------------
        # BOX
        # ----------------------------------------------------------------------
        elif "box" in bv:

            b = bv["box"]

            center_local = Rhino.Geometry.Point3d(b[0], b[1], b[2])

            # IMPORTANT FIX
            world_center = (
                transform_point_by_matrix(center_local, transform)
                if transform
                else center_local
            )

            vX = Rhino.Geometry.Vector3d(b[3], b[4], b[5])

            vY = Rhino.Geometry.Vector3d(b[6], b[7], b[8])

            vZ = Rhino.Geometry.Vector3d(b[9], b[10], b[11])

            # IMPORTANT FIX
            if transform:
                vX = transform_vector_by_matrix(vX, transform)
                vY = transform_vector_by_matrix(vY, transform)
                vZ = transform_vector_by_matrix(vZ, transform)

            self.logger.log(
                f" * Tip: BOX | "
                f"Centru ECEF: "
                f"{world_center.X:.0f}, "
                f"{world_center.Y:.0f}, "
                f"{world_center.Z:.0f}"
            )

            ptX = self.center_ecef.X - world_center.X
            ptY = self.center_ecef.Y - world_center.Y
            ptZ = self.center_ecef.Z - world_center.Z

            def dot(x1, y1, z1, x2, y2, z2):
                return x1 * x2 + y1 * y2 + z1 * z2

            lx2 = dot(vX.X, vX.Y, vX.Z, vX.X, vX.Y, vX.Z)

            ly2 = dot(vY.X, vY.Y, vY.Z, vY.X, vY.Y, vY.Z)

            lz2 = dot(vZ.X, vZ.Y, vZ.Z, vZ.X, vZ.Y, vZ.Z)

            if lx2 == 0 or ly2 == 0 or lz2 == 0:
                self.discarded_tiles += 1
                return -1

            px = dot(ptX, ptY, ptZ, vX.X, vX.Y, vX.Z) / lx2

            py = dot(ptX, ptY, ptZ, vY.X, vY.Y, vY.Z) / ly2

            pz = dot(ptX, ptY, ptZ, vZ.X, vZ.Y, vZ.Z) / lz2

            EPS = 0.01

            contains = abs(px) <= (1.0 + EPS) and abs(py) <= (1.0 + EPS) and abs(pz) <= 10.0

            self.logger.log(
                f"   -> Proiecții Cutie: " f"pX:{px:.2f} " f"pY:{py:.2f} " f"pZ:{pz:.2f}"
            )

            self.logger.log(f"   -> Contains (Tier 0)? = {contains}")

            if contains:
                return 0

            dist = world_center.DistanceTo(self.center_ecef)

            # IMPORTANT FIX
            diag = (
                math.sqrt(
                    vX.Length * vX.Length + vY.Length * vY.Length + vZ.Length * vZ.Length
                )
                * 2.0
            )

            overlaps = dist <= (diag + self.safe_radius)

            self.logger.log(
                f"   -> Overlaps (Tier 1)? "
                f"Dist({dist:.0f}) <= "
                f"Diag({diag:.0f}) + "
                f"SafeRad({self.safe_radius}) "
                f"= {overlaps}"
            )

            if overlaps:
                return 1

            self.discarded_tiles += 1
            return -1

        # ----------------------------------------------------------------------
        # SPHERE
        # ----------------------------------------------------------------------
        elif "sphere" in bv:

            s = bv["sphere"]

            center_local = Rhino.Geometry.Point3d(s[0], s[1], s[2])

            world_center = (
                transform_point_by_matrix(center_local, transform)
                if transform
                else center_local
            )

            dist = world_center.DistanceTo(self.center_ecef)

            self.logger.log(
                f" * Tip: SPHERE | "
                f"Centru: "
                f"{world_center.X:.0f}, "
                f"{world_center.Y:.0f}, "
                f"{world_center.Z:.0f} | "
                f"Rază: {s[3]:.0f}"
            )

            contains = dist <= (s[3] + 1000.0)

            self.logger.log(f"   -> Contains (Tier 0)? = {contains}")

            if contains:
                return 0

            overlaps = dist <= (s[3] + self.safe_radius)

            self.logger.log(f"   -> Overlaps (Tier 1)? = {overlaps}")

            if overlaps:
                return 1

            self.discarded_tiles += 1
            return -1

        return 1

    def distance_to(self, bv, transform):
        if not bv: return 0.0
        if "sphere" in bv:
            s = bv["sphere"]
            center = Rhino.Geometry.Point3d(s[0], s[1], s[2])
            if transform: center = transform_point_by_matrix(center, transform)
            return center.DistanceTo(self.center_ecef)
        elif "box" in bv:
            b = bv["box"]
            center = Rhino.Geometry.Point3d(b[0], b[1], b[2])
            if transform: center = transform_point_by_matrix(center, transform)
            return center.DistanceTo(self.center_ecef)
        elif "region" in bv:
            w, s, e, n, minH, maxH = bv["region"]
            c_lon_deg = math.degrees((w + e) / 2.0)
            c_lat_deg = math.degrees((s + n) / 2.0)
            center = from_geographic(c_lat_deg, c_lon_deg, (minH + maxH) / 2.0)
            if transform: center = transform_point_by_matrix(center, transform)
            return center.DistanceTo(self.center_ecef)
        return 0.0


# ---------------------------------------------------------------------------
# Main dialog
# ---------------------------------------------------------------------------
class GoogleEarthDownloaderDialog(forms.Dialog[bool]):
    def __init__(self):
        super().__init__()
        self.Title     = "Google Earth 3D Tiles Downloader"
        self.Padding   = drawing.Padding(15)
        self.Resizable = True
        self.Width     = 550
        self.Height    = 550

        self._stop_event = threading.Event()

        default_api_key = ""
        doc_path = sc.doc.Path
        if doc_path:
            api_file = os.path.join(os.path.dirname(doc_path), "map-tiles-api.txt")
            if os.path.exists(api_file):
                try:
                    with open(api_file, 'r') as f:
                        default_api_key = f.read().strip()
                except Exception: pass

        self.lbl_lat  = forms.Label();          self.lbl_lat.Text  = "Latitude:"
        self.txt_lat  = forms.TextBox();         self.txt_lat.Text  = "44.436623"
        self.lbl_lon  = forms.Label();          self.lbl_lon.Text  = "Longitude:"
        self.txt_lon  = forms.TextBox();         self.txt_lon.Text  = "26.099468"
        self.lbl_radius = forms.Label();        self.lbl_radius.Text = "Download radius (meters):"
        self.num_radius = forms.NumericStepper(); self.num_radius.Value = 200; self.num_radius.MaxValue = 50000; self.num_radius.MinValue = 1
        self.lbl_lod  = forms.Label();          self.lbl_lod.Text  = "Level of Detail (LOD):"
        self.drop_lod = forms.DropDown()
        self.drop_lod.DataStore = ["LOD 1 (lowest — ~200m)", "LOD 2 (~60m)", "LOD 3 (~30m)", "LOD 4 (~15m)", "LOD 5 (~7m)", "LOD 6 (highest — ~3m)"]
        self.drop_lod.SelectedIndex = 2

        self.lbl_api  = forms.Label();          self.lbl_api.Text  = "Google API Key:"
        self.txt_api  = forms.TextArea();        self.txt_api.Height = 50; self.txt_api.Text = default_api_key

        self.btn_api_link = forms.LinkButton(); self.btn_api_link.Text = "Generează un Google API Key (Map Target API)"
        self.btn_api_link.Click += self.on_api_link_click

        self.progress_bar = forms.ProgressBar(); self.progress_bar.MinValue = 0; self.progress_bar.MaxValue = 100; self.progress_bar.Value = 0
        self.lbl_status   = forms.Label();       self.lbl_status.Text = "Pregătit."
        self.status_label = forms.Label();       self.status_label.Text = "Ready"

        self.btn_download = forms.Button(); self.btn_download.Text = "Download & Import"; self.btn_download.Click += self.on_download_click
        self.btn_stop     = forms.Button(); self.btn_stop.Text = "Stop"; self.btn_stop.Enabled = False;    self.btn_stop.Click     += self.on_stop_click

        layout = forms.DynamicLayout()
        layout.Spacing = drawing.Size(10, 10)
        layout.AddRow(self.lbl_lat,   self.txt_lat)
        layout.AddRow(self.lbl_lon,   self.txt_lon)
        layout.AddRow(self.lbl_radius, self.num_radius)
        layout.AddRow(self.lbl_lod,   self.drop_lod)
        layout.AddRow(self.lbl_api,   self.txt_api)
        layout.AddRow(None, self.btn_api_link)
        layout.AddRow(None)
        layout.AddSeparateRow(self.progress_bar)
        layout.AddSeparateRow(self.lbl_status)
        layout.AddSeparateRow(self.status_label)
        layout.AddRow(None)

        btn_row = forms.DynamicLayout(); btn_row.Spacing = drawing.Size(8, 0)
        btn_row.BeginHorizontal()
        btn_row.Add(self.btn_download, True, True); btn_row.Add(self.btn_stop, False, True)
        btn_row.EndHorizontal()
        layout.AddSeparateRow(btn_row)
        
        self.Content = layout

    def _ui(self, fn):  Rhino.RhinoApp.InvokeOnUiThread(System.Action(fn))
    def _log(self, msg): self._ui(lambda m=msg: Rhino.RhinoApp.WriteLine(m))

    def _set_status(self, text, progress=None):
        def _apply(t=text, p=progress):
            self.lbl_status.Text = t
            if p is not None:
                self.progress_bar.Value = max(0, min(100, int(p)))
        self._ui(_apply)

    def update_status_bar(self):

        try:

            target = getattr(sc, "g3dt_target", None)

            if not target:
                return

            txt = (
                f"Căutare - Verificate: {target.processed_tiles} | "
                f"În Cache: {target.cached_tiles} | "
                f"Respinse (Discard): {target.discarded_tiles}"
            )

            def _set():
                self.status_label.Text = txt
                Rhino.RhinoApp.SetCommandPrompt(txt)

            Rhino.RhinoApp.InvokeOnUiThread(
                Action(_set)
            )

        except:
            pass

    def _set_running(self, running):
        def _apply(r=running):
            self.btn_download.Enabled = not r
            self.btn_stop.Enabled     = r
        self._ui(_apply)

    def on_api_link_click(self, sender, e):
        import webbrowser
        webbrowser.open("https://developers.google.com/maps/documentation/tile/get-api-key")

    def on_download_click(self, sender, e):
        self._stop_event.clear()
        self._set_running(True)
        self.progress_bar.Value = 0
        self.lbl_status.Text    = "Se inițializează..."
        Rhino.RhinoApp.WriteLine("\n=======================================================")
        Rhino.RhinoApp.WriteLine("=== Google Earth 3D Tiles Download Started ===")
        Rhino.RhinoApp.WriteLine("=======================================================")

        t = threading.Thread(
            target=self._download_worker,
            args=(
                self.txt_lat.Text, self.txt_lon.Text,
                self.txt_api.Text.strip(),
                float(self.num_radius.Value),
                self.drop_lod.SelectedIndex + 1,
            )
        )
        t.daemon = True
        t.start()

    def on_stop_click(self, sender, e):
        self._stop_event.set()
        self._set_status("Oprire în curs...")
        self.btn_stop.Enabled = False
        self._log("\n[!] Oprit de utilizator. Aștept procesele active...")

    # ── Background worker (3-Pass System) ───────────────────────────────────
    def _download_worker(self, lat_str, lon_str, api_key, radius_m, lod_index):
        lod_thresholds       = {1: 200., 2: 60., 3: 30., 4: 15., 5: 7., 6: 3.}
        geom_error_threshold = lod_thresholds[lod_index]

        doc_path = sc.doc.Path
        if doc_path:
            base      = os.path.dirname(doc_path)
            temp_dir  = os.path.join(base, "temp_3dtiles")
            cache_dir = os.path.join(base, "temp_cache")
        else:
            temp_dir  = os.path.join(tempfile.gettempdir(), "Rhino_3DTiles")
            cache_dir = os.path.join(tempfile.gettempdir(), "Rhino_3DCache")

        os.makedirs(temp_dir,  exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)

        log_file_path = os.path.join(temp_dir, "g3dt-rhino_log.txt")
        sys_logger = ExhaustiveLogger(log_file_path)
        self._log(f"[*] Fișier de log detaliat: {log_file_path}")
        sys_logger.log(f"--- SETĂRI CĂUTARE ---")
        sys_logger.log(f"Nivel Detaliu Țintă: LOD {lod_index} (Eroare maximă permisă: {geom_error_threshold})")

        aoi = TargetLocation(float(lat_str), float(lon_str), radius_m, sys_logger)
        sc.g3dt_target = aoi

        target_geometries = [] # Lista unde adunam URL-urile in Faza 1
        
        session_token = None
        root_url = ("https://tile.googleapis.com/v1/3dtiles/root.json?" + urllib.parse.urlencode({'key': api_key}))

        priority_queue = []
        tie_breaker    = itertools.count()
        # Items are: (tier, -geom_err, dist, tie_breaker, action_type, item_data, parent_xform, url_context)
        heapq.heappush(priority_queue, (0, -100000.0, 0.0, next(tie_breaker), 'fetch', root_url, Rhino.Geometry.Transform.Identity, None))

        max_concurrent = 4 
        futures    = set()
        future_map = {}

        try:
            # =========================================================================
            # FAZA 1: CAUTARE (0% - 33%)
            # =========================================================================
            self._log("\n=== FAZA 1: Căutare Ierarhică a Geometriei ===")
            sys_logger.log("\n=== START FAZA 1: CĂUTARE ===")
            
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_concurrent) as executor:
                while (priority_queue or futures):
                    if self._stop_event.is_set(): break

                    while priority_queue:
                        q_type = priority_queue[0][4]

                        if q_type == 'glb':
                            item = heapq.heappop(priority_queue)
                            _, _, _, _, _, url, node_xform, node_dict = item
                            target_geometries.append((url, node_xform, node_dict))
                            sys_logger.log(f"[ADĂUGAT LA CĂUTARE] Tile [{len(target_geometries)}] găsit la URL: {url.split('?')[0][-60:]}")
                            
                            self._set_status(f"Căutare... Găsite: {len(target_geometries)} | Proc: {aoi.processed_tiles} | Disc: {aoi.discarded_tiles} | Cache: {aoi.cached_tiles}", 15)
                            self.update_status_bar()
                            continue

                        elif q_type == 'node':
                            item = heapq.heappop(priority_queue)
                            _, _, _, _, _, node_dict, parent_xform, url = item

                            node_xform = parent_xform
                            if "transform" in node_dict:
                                local = matrix_from_3dtiles_transform(node_dict["transform"])
                                node_xform = parent_xform * local

                            c_tier = 1 
                            c_dist = 0.0
                            if "boundingVolume" in node_dict:
                                eval_result = aoi.evaluate_node(node_dict["boundingVolume"], node_xform, url)
                                if eval_result == -1:
                                    if aoi.processed_tiles % 20 == 0:
                                        self._set_status(f"Căutare... Găsite: {len(target_geometries)} | Proc: {aoi.processed_tiles} | Disc: {aoi.discarded_tiles} | Cache: {aoi.cached_tiles}", 15)
                                        self.update_status_bar()
                                    continue
                                c_tier = eval_result
                                c_dist = aoi.distance_to(node_dict["boundingVolume"], node_xform)

                            geom_err = node_dict.get("geometricError", 0.0)
                            content  = node_dict.get("content", {})
                            content_uri = content.get("uri") or content.get("url")
                            
                            children = node_dict.get("children", [])
                            is_leaf = len(children) == 0

                            if content_uri:
                                if session_token is None:
                                    tok = extract_session_token(content_uri)
                                    if tok: session_token = tok

                                resolved_url = urllib.parse.urljoin(url, content_uri)
                                full_url  = make_url_auth(resolved_url, api_key, session_token)
                                uri_lower = urllib.parse.urlparse(full_url).path.lower()

                                if uri_lower.endswith('.json'):
                                    heapq.heappush(priority_queue, (c_tier, -geom_err, c_dist, next(tie_breaker), 'fetch', full_url, node_xform, None))
                                elif geom_err <= geom_error_threshold or is_leaf:
                                    heapq.heappush(priority_queue, (c_tier, -geom_err, c_dist, next(tie_breaker), 'glb', full_url, node_xform, node_dict))
                                    continue

                            for child in children:
                                heapq.heappush(priority_queue, (c_tier, -geom_err, c_dist, next(tie_breaker), 'node', child, node_xform, url))

                            if aoi.processed_tiles % 20 == 0:
                                self._set_status(f"Căutare... Găsite: {len(target_geometries)} | Proc: {aoi.processed_tiles} | Disc: {aoi.discarded_tiles} | Cache: {aoi.cached_tiles}", 15)
                                self.update_status_bar()
                            continue

                        elif q_type == 'fetch':
                            if len(futures) < max_concurrent:
                                item = heapq.heappop(priority_queue)
                                tier, neg_geom_err, dist, _, _, full_url, node_xform, _ = item
                                fut = executor.submit(fetch_url, full_url, cache_dir)
                                futures.add(fut)
                                future_map[fut] = (full_url, node_xform, tier, neg_geom_err, dist)
                                continue
                            else:
                                break 

                    if not futures and not priority_queue: break
                    if not futures: continue

                    done, futures = concurrent.futures.wait(futures, return_when=concurrent.futures.FIRST_COMPLETED)

                    for fut in done:
                        url, parent_xform, p_tier, p_neg_geom_err, p_dist = future_map.pop(fut)
                        try:
                            data, was_cached, _ = fut.result()
                            if was_cached: aoi.cached_tiles += 1
                            if data is None: continue 
                        except Exception as e:
                            sys_logger.log(f"[EROARE REȚEA] Eșec la {url}: {e}")
                            continue

                        path_lower = urllib.parse.urlparse(url).path.lower()

                        if path_lower.endswith('.json'):
                            try: tileset = json.loads(data.decode('utf-8'))
                            except Exception: continue

                            root_node = tileset.get("root", tileset)
                            heapq.heappush(priority_queue, (p_tier, p_neg_geom_err, p_dist, next(tie_breaker), 'node', root_node, parent_xform, url))

            if not target_geometries:
                self._log("\n[!] Căutare oprită: Nu s-a găsit geometrie validă la aceste coordonate.")
                self._set_status("Gata — Nicio geometrie găsită.", 0)
                self._set_running(False)
                return

            # =========================================================================
            # FAZA 2: DESCARCARE (33% - 66%)
            # =========================================================================
            self._log("\n=== FAZA 2: Descărcare și Repacking Binar ===")
            sys_logger.log("\n=== START FAZA 2: DESCĂRCARE Binară ===")
            
            downloaded = []
            tile_count = 0
            total_targets = len(target_geometries)
            
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_concurrent) as executor:
                dl_futures = {}
                for url, parent_xform, node_dict in target_geometries:
                    fut = executor.submit(fetch_url, url, cache_dir)
                    dl_futures[fut] = (url, parent_xform, node_dict)

                for fut in concurrent.futures.as_completed(dl_futures):
                    if self._stop_event.is_set(): break
                    
                    url, parent_xform, node_dict = dl_futures[fut]
                    try:
                        data, was_cached, _ = fut.result()
                        if was_cached: aoi.cached_tiles += 1
                        if data is None: continue
                    except Exception as e:
                        sys_logger.log(f"[EROARE DESCĂRCARE] Nu s-a putut lua {url}. Eroare: {e}")
                        continue
                        
                    path_lower = urllib.parse.urlparse(url).path.lower()
                    is_b3dm = path_lower.endswith('.b3dm')
                    
                    if is_b3dm:
                        glb_data, rtc_center = strip_b3dm(data)
                        if rtc_center is None: rtc_center = extract_glb_rtc(glb_data)
                    else:
                        glb_data = data
                        rtc_center = extract_glb_rtc(data)

                    file_path = os.path.join(temp_dir, f"tile_{tile_count:04d}.glb")
                    with open(file_path, 'wb') as f: f.write(glb_data)

                    if rtc_center:
                        rtc_t = Rhino.Geometry.Transform.Translation(rtc_center[0], rtc_center[1], rtc_center[2])
                        tile_xform = parent_xform * rtc_t
                    else:
                        tile_xform = parent_xform

                    process_and_repack_glb(file_path, tile_count, None)

                    downloaded.append({'path': file_path, 'transform': tile_xform, 'node_dict': node_dict, 'url': url})
                    tile_count += 1
                    
                    sys_logger.log(f"[DESCĂRCAT ȘI PROCESAT] Tile {tile_count}/{total_targets} din URL: {url.split('?')[0][-60:]}")
                    
                    prog = 33 + int((tile_count / total_targets) * 33)
                    self._set_status(f"Faza 2 (Descărcare): {tile_count}/{total_targets} finalizate...", prog)

            # Transmitere catre Rhino Main Thread
            if downloaded:
                stopped = self._stop_event.is_set()
                self._ui(lambda d=downloaded, la=lat_str, lo=lon_str, lod=lod_index, s=stopped: self._import_to_rhino(d, la, lo, lod, s))

        except Exception:
            import traceback
            self._log("EXCEPTION:\n" + traceback.format_exc())
            self._set_status("Eroare — Vezi command history.", 0)
            self._set_running(False)

    # =========================================================================
    # FAZA 3: IMPORT SI POSTPROCESARE (66% - 100%)
    # =========================================================================
    def _import_to_rhino(self, downloaded, lat_str, lon_str, lod, was_stopped):
        self._log("\n=== FAZA 3: Importare in Rhino ===")
        self._set_status("Faza 3: Inițializare import Rhino...", 66)
        doc = sc.doc

        ecef_to_local = build_ecef_to_local(float(lat_str), float(lon_str))

        main_name = "Google Earth 3D Tiles"
        main_idx  = doc.Layers.FindByFullPath(main_name, -1)
        if main_idx < 0:
            ml = Rhino.DocObjects.Layer(); ml.Name = main_name
            main_idx = doc.Layers.Add(ml)

        sub_name = f"Loc_{lat_str}_{lon_str}_LOD{lod}"
        sub_full = f"{main_name}::{sub_name}"
        sub_idx  = doc.Layers.FindByFullPath(sub_full, -1)
        
        if sub_idx < 0:
            sl = Rhino.DocObjects.Layer()
            sl.Name = sub_name
            sl.ParentLayerId = doc.Layers[main_idx].Id
            sub_idx = doc.Layers.Add(sl)
        doc.Layers.SetCurrentLayerIndex(sub_idx, True)

        settings = Rhino.DocObjects.ObjectEnumeratorSettings()

        for i, item in enumerate(downloaded):
            path       = item['path']
            tile_xform = item['transform']
            node_dict  = item.get('node_dict', {})
            tile_url   = item.get('url', '')
            total_xform = ecef_to_local * tile_xform

            before_ids = {obj.Id for obj in doc.Objects.GetObjectList(settings)}
            before_mats = {m.Id for m in doc.Materials}

            Rhino.RhinoApp.RunScript('_-Import "%s" _Enter' % path, False)

            for mat in doc.Materials:
                if mat.Id not in before_mats:
                    mat.Name = f"Tile_{i}_{mat.Name}"
                    mat.DisableLighting = True
                    mat.CommitChanges()

            after_ids  = {obj.Id for obj in doc.Objects.GetObjectList(settings)}

            for oid in (after_ids - before_ids):
                doc.Objects.Transform(oid, total_xform, True)
                obj = doc.Objects.FindId(oid)
                if obj:
                    ud = obj.Attributes.UserDictionary
                    ud.Set("TileURL", tile_url)
                    ud.Set("Latitude", lat_str)
                    ud.Set("Longitude", lon_str)
                    ud.Set("LOD_Threshold", str(lod))
                    if node_dict:
                        ud.Set("GeometricError", str(node_dict.get("geometricError", 0.0)))
                        content = node_dict.get("content", {})
                        content_uri = content.get("uri") or content.get("url", "")
                        ud.Set("TileCode", content_uri)
                    obj.CommitChanges()

            import_progress = 66 + int(((i + 1) / len(downloaded)) * 34)            
            self._set_status(f"Faza 3 (Postprocesare): Import {i + 1} / {len(downloaded)}...", import_progress)

        self._log("\n=== Finalizare ===")
        self._set_status("Finalizare: Curățare vizuală...", 99)

        layer_objs = doc.Objects.FindByLayer(sub_name)
        mesh_objects = [obj for obj in layer_objs if obj.ObjectType == Rhino.DocObjects.ObjectType.Mesh]
        if mesh_objects:
            processed_mats = set()
            for obj in mesh_objects:
                mat_idx = obj.Attributes.MaterialIndex
                if mat_idx >= 0 and mat_idx not in processed_mats:
                    mat = doc.Materials[mat_idx]
                    mat.DisableLighting = True 
                    doc.Materials.Modify(mat, mat_idx, True)
                    processed_mats.add(mat_idx)

        doc.Views.Redraw()
        
        if was_stopped:
            final_msg = f"Oprit: S-au procesat {len(downloaded)} tile-uri."
            self._log(f"\n[X] Sarcina anulată parțial. Total adus in Rhino: {len(downloaded)}.")
        else:
            final_msg = f"Succes: {len(downloaded)} tile-uri importate!"
            self._log(f"\n[OK] Sarcina completă! {len(downloaded)} mesh-uri adăugate pe layer-ul '{sub_name}'.")
            
        self._set_status(final_msg, 100)
        self._set_running(False)

def main():
    dialog = GoogleEarthDownloaderDialog()
    sc.g3dt_ui = dialog
    dialog.ShowModal(Rhino.UI.RhinoEtoApp.MainWindow)

if __name__ == "__main__":
    main()
