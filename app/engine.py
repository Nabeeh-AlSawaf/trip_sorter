"""Neural networks: face detection (SCRFD), face recognition (ArcFace), object detection (YOLOX)."""
import os, sys, threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import cv2, numpy as np
import onnxruntime as ort
import governor
from config import MODELS

os.environ.setdefault("CUDA_CACHE_MAXSIZE", str(4 << 30))  # let the driver keep compiled GPU code between starts
cv2.setNumThreads(1)  # parallelism comes from many files at once
ort.set_default_logger_severity(3)
if sys.platform == "win32":
    # cuDNN opens some of its own parts by name while running. onnxruntime's preload list misses the newer
    # ones (cudnn_engines_tensor_ir64_9.dll), so put every NVIDIA library folder on the search path.
    for d in sorted((Path(ort.__file__).parent.parent / "nvidia").glob("*/bin")):
        os.add_dll_directory(str(d))
        os.environ["PATH"] = f"{d}{os.pathsep}{os.environ.get('PATH', '')}"
if hasattr(ort, "preload_dlls"):
    try:
        ort.preload_dlls()
    except Exception:
        pass

COCO = ("person,bicycle,car,motorcycle,airplane,bus,train,truck,boat,traffic light,fire hydrant,stop sign,"
        "parking meter,bench,bird,cat,dog,horse,sheep,cow,elephant,bear,zebra,giraffe,backpack,umbrella,"
        "handbag,tie,suitcase,frisbee,skis,snowboard,sports ball,kite,baseball bat,baseball glove,skateboard,"
        "surfboard,tennis racket,bottle,wine glass,cup,fork,knife,spoon,bowl,banana,apple,sandwich,orange,"
        "broccoli,carrot,hot dog,pizza,donut,cake,chair,couch,potted plant,bed,dining table,toilet,tv,laptop,"
        "mouse,remote,keyboard,cell phone,microwave,oven,toaster,sink,refrigerator,book,clock,vase,scissors,"
        "teddy bear,hair drier,toothbrush").split(",")
BATCH = 8
REF = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655],
                [70.7299, 92.2041]], np.float32)


cpu_only = False


def providers():
    if cpu_only:
        return ["CPUExecutionProvider"]
    have = ort.get_available_providers()
    out = []
    if "CUDAExecutionProvider" in have:
        out.append(("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC",
                                              "cudnn_conv_use_max_workspace": "0",
                                              "arena_extend_strategy": "kSameAsRequested"}))
    if "DmlExecutionProvider" in have:
        out.append("DmlExecutionProvider")
    return out + ["CPUExecutionProvider"]


def best_provider():
    p = providers()[0]
    return (p if isinstance(p, str) else p[0]).replace("ExecutionProvider", "")


class Net:
    """A network with its own thread. CUDA sets up cuDNN again for every thread that calls it, which takes up to
    a minute and extra video memory each time, so all callers go through the same one."""
    def __init__(self, name, shape):
        self.thread = ThreadPoolExecutor(1)
        self.s = _session(name)
        self.input, self.shape = self.s.get_inputs()[0].name, shape

    def __call__(self, x):
        return self.thread.submit(governor.run, self.s.run, None, {self.input: x}).result()

    def warm_up(self):
        self.thread.submit(self.s.run, None, {self.input: np.zeros(self.shape, np.float32)}).result()


def _session(name):
    if not (MODELS / name).exists():
        raise RuntimeError(f"The model {name} is missing. Run \"1 - Install\" again to download it.")
    so = ort.SessionOptions()
    provs = providers()
    if "DmlExecutionProvider" in provs:
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(str(MODELS / name), so, providers=provs)


def letterbox(img, size, fill=0):
    h, w = img.shape[:2]
    r = min(size / w, size / h)
    nw, nh = max(1, round(w * r)), max(1, round(h * r))
    out = np.full((size, size, 3), fill, np.uint8)
    out[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
    return out, r


def nms(boxes, scores, thr):
    if not len(boxes):
        return []
    xywh = np.column_stack([boxes[:, :2], boxes[:, 2:] - boxes[:, :2]])
    return np.array(cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), 0.0, thr)).reshape(-1).tolist()


class Engine:
    def __init__(self):
        # The GPU re-plans every layer when an input changes shape, which costs far more than the work itself.
        # So each session only ever sees one shape: one detector per size, and faces in fixed batches.
        self.det = {s: Net("det_10g.onnx", (1, 3, s, s)) for s in (640, 1280)}
        self.rec, self.obj = Net("w600k_r50.onnx", (BATCH, 3, 112, 112)), Net("yolox_m.onnx", (1, 3, 640, 640))
        self.anchors = {}
        g, st = [], []
        for s in (8, 16, 32):
            n = 640 // s
            yy, xx = np.mgrid[:n, :n]
            g.append(np.stack([xx, yy], -1).reshape(-1, 2)); st.append(np.full((n * n, 1), s))
        self.grid, self.stride = np.concatenate(g), np.concatenate(st)

    def warm_up(self):
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(Net.warm_up, [*self.det.values(), self.rec, self.obj]))

    @property
    def device(self):
        return self.det[640].s.get_providers()[0].replace("ExecutionProvider", "")

    def _detect(self, img, size, thr=0.5):
        lb, r = letterbox(img, size)
        out = self.det[size](cv2.dnn.blobFromImage(lb, 1 / 128, (size, size), (127.5,) * 3, swapRB=True))
        B, S, K = [], [], []
        for i, s in enumerate((8, 16, 32)):
            sc = out[i].reshape(-1)
            keep = np.where(sc >= thr)[0]
            if not len(keep):
                continue
            if (size, s) not in self.anchors:
                n = size // s
                yy, xx = np.mgrid[:n, :n]
                self.anchors[size, s] = np.repeat(np.stack([xx, yy], -1).reshape(-1, 2), 2, 0) * float(s)
            c = self.anchors[size, s][keep]
            d = out[i + 3].reshape(-1, 4)[keep] * s
            k = out[i + 6].reshape(-1, 5, 2)[keep] * s
            B.append(np.column_stack([c - d[:, :2], c + d[:, 2:]])); S.append(sc[keep]); K.append(k + c[:, None])
        if not B:
            return np.zeros((0, 4)), np.zeros(0), np.zeros((0, 5, 2))
        return np.concatenate(B) / r, np.concatenate(S), np.concatenate(K) / r

    def faces(self, img, thorough=True):
        """[{box, score, emb}] - box in pixels of img."""
        sizes = [640] + ([1280] if thorough and max(img.shape[:2]) > 800 else [])
        parts = [self._detect(img, s) for s in sizes]
        B, S, K = (np.concatenate([p[i] for p in parts]) for i in range(3))
        idx = [i for i in nms(B, S, 0.4) if min(B[i, 2] - B[i, 0], B[i, 3] - B[i, 1]) >= 14]
        if not idx:
            return []
        crops = []
        for i in idx:
            M, _ = cv2.estimateAffinePartial2D(K[i].astype(np.float32), REF, method=cv2.LMEDS)
            if M is None:
                M = np.float32([[1, 0, 0], [0, 1, 0]])
            crops.append(cv2.warpAffine(img, M, (112, 112)))
        E = []
        for a in range(0, len(crops), BATCH):
            blob = cv2.dnn.blobFromImages(crops[a:a + BATCH], 1 / 127.5, (112, 112), (127.5,) * 3, swapRB=True)
            n = len(blob)
            if self.device != "CPU" and n < BATCH:
                blob = np.concatenate([blob, np.zeros((BATCH - n, *blob.shape[1:]), blob.dtype)])
            E.append(self.rec(blob)[0][:n])
        E = np.concatenate(E)
        E /= np.linalg.norm(E, axis=1, keepdims=True) + 1e-9
        return [{"box": B[i].astype(float), "score": float(S[i]), "emb": e} for i, e in zip(idx, E)]

    def objects(self, img, thr=0.45):
        """[(label, score, box)]"""
        lb, r = letterbox(img, 640, 114)
        o = self.obj(lb.transpose(2, 0, 1)[None].astype(np.float32))[0][0]
        conf = o[:, 4:5] * o[:, 5:]
        cls = conf.argmax(1)
        sc = conf[np.arange(len(conf)), cls]
        k = sc >= thr
        if not k.any():
            return []
        xy = (o[k, :2] + self.grid[k]) * self.stride[k]
        wh = np.exp(o[k, 2:4]) * self.stride[k]
        box, sc, cls = np.column_stack([xy - wh / 2, xy + wh / 2]) / r, sc[k], cls[k]
        keep = nms(box + cls[:, None] * 10000.0, sc, 0.5)
        return [(COCO[cls[i]], float(sc[i]), box[i].astype(float)) for i in keep]


def working_engine():
    """An engine that has proved it can process a frame. A broken GPU setup means slow, not stuck."""
    global cpu_only
    test = np.zeros((1080, 1920, 3), np.uint8)
    try:
        e = Engine()
        e.warm_up()
        e.faces(test); e.objects(test)
        return e
    except Exception as x:
        if cpu_only:
            raise
        print("The GPU could not run the AI, using the CPU instead:", str(x)[:300])
        cpu_only = True
        return Engine()


class Pool:
    """One shared set of networks. Any number of files prepare frames in parallel, and the four networks
    overlap with each other, without paying for several copies in video memory."""
    def __init__(self):
        self.engine, self.lock, self.device = None, threading.Lock(), None

    def ensure(self):
        with self.lock:
            if not self.engine:
                self.engine = working_engine()
                self.device = self.engine.device

    def analyse(self, img, thorough):
        return self.engine.faces(img, thorough), self.engine.objects(img)


pool = Pool()
