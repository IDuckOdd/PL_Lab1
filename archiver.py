import argparse
import bz2
import os
import sys
import time
import threading
import tarfile
import shutil
from pathlib import Path
from enum import Enum

try:
    import zstandard as zstd
    HAS_ZSTD = True
except ImportError:
    HAS_ZSTD = False

class Algo(Enum):
    BZ2 = "bz2"
    ZSTD = "zstd"

class ProgressBar(threading.Thread):
    def __init__(self, total_bytes, message="Прогресс"):
        super().__init__()
        self.total_bytes = total_bytes
        self.current_bytes = 0
        self.message = message
        self.stop_event = threading.Event()
        self.daemon = True
        self.lock = threading.Lock()

    def update(self, size):
        with self.lock:
            self.current_bytes += size

    def _draw(self, force_total=False):
        bar_len = 30
        with self.lock:
            curr = self.total_bytes if force_total else self.current_bytes
            total = self.total_bytes
        
        percent = (curr / total) if total > 0 else 1.0
        filled = int(bar_len * percent)
        bar = "█" * filled + "░" * (bar_len - filled)
        sys.stdout.write(f"\r{self.message}: [{bar}] {percent*100:.1f}%")
        sys.stdout.flush()

    def run(self):
        while not self.stop_event.is_set():
            self._draw()
            time.sleep(0.05)

    def stop(self):
        self.stop_event.set()
        self._draw(force_total=True)
        sys.stdout.write("\n")

def get_dir_size(path):
    return sum(f.stat().st_size for f in Path(path).rglob('*') if f.is_file())

def compress(source: Path, dest: Path, algo: Algo, pbar=None):
    if source.is_dir():
        if algo == Algo.ZSTD:
            cctx = zstd.ZstdCompressor(level=3)
            with open(dest, 'wb') as f_out, cctx.stream_writer(f_out) as zstream:
                with tarfile.open(fileobj=zstream, mode='w|') as tar:
                    for file_path in source.rglob('*'):
                        if file_path.is_file():
                            arcname = file_path.relative_to(source.parent)
                            tar.add(file_path, arcname=arcname)
                            if pbar: pbar.update(file_path.stat().st_size)
        else:
            with tarfile.open(dest, mode="w:bz2") as tar:
                for file_path in source.rglob('*'):
                    if file_path.is_file():
                        arcname = file_path.relative_to(source.parent)
                        tar.add(file_path, arcname=arcname)
                        if pbar: pbar.update(file_path.stat().st_size)
    else:
        with open(source, 'rb') as f_in:
            if algo == Algo.ZSTD:
                cctx = zstd.ZstdCompressor(level=3)
                with open(dest, 'wb') as f_out, cctx.stream_writer(f_out) as zstream:
                    while chunk := f_in.read(1024*1024):
                        zstream.write(chunk)
                        if pbar: pbar.update(len(chunk))
            else:
                with bz2.open(dest, 'wb') as f_out:
                    while chunk := f_in.read(1024*1024):
                        f_out.write(chunk)
                        if pbar: pbar.update(len(chunk))

def extract(source: Path, dest: Path, algo: Algo, pbar=None):
    if not dest.exists() and (source.is_dir() or ".tar" in source.name.lower()):
        dest.mkdir(parents=True, exist_ok=True)
    
    is_tar = '.tar' in source.name.lower()

    if algo == Algo.ZSTD:
        dctx = zstd.ZstdDecompressor()
        with open(source, 'rb') as f_in, dctx.stream_reader(f_in) as zstream:
            if is_tar:
                with tarfile.open(fileobj=zstream, mode='r|') as tar:
                    for member in tar:
                        tar.extract(member, path=dest, filter='data' if hasattr(tarfile, 'data_filter') else None)
                        if pbar: pbar.update(member.size if member.isfile() else 0)
            else:
                out_path = dest / source.stem if dest.is_dir() else dest
                with open(out_path, 'wb') as f_out:
                    while chunk := zstream.read(1024*1024):
                        f_out.write(chunk)
                        if pbar: pbar.update(len(chunk))
    else:
        if is_tar or tarfile.is_tarfile(source):
            with tarfile.open(source, mode="r:bz2") as tar:
                for member in tar:
                    tar.extract(member, path=dest, filter='data' if hasattr(tarfile, 'data_filter') else None)
                    if pbar: pbar.update(member.size if member.isfile() else 0)
        else:
            out_path = dest / source.stem if dest.is_dir() else dest
            with bz2.open(source, 'rb') as f_in, open(out_path, 'wb') as f_out:
                while chunk := f_in.read(1024*1024):
                    f_out.write(chunk)
                    if pbar: pbar.update(len(chunk))

def main():
    parser = argparse.ArgumentParser(description="Архиватор")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("-c", "--compress", nargs=2, metavar=('SOURCE', 'TARGET'), help="Режим сжатия. Аргументы: ИСТОЧНИК (файл/папка) и ЦЕЛЬ (имя архива).")
    group.add_argument("-x", "--extract", nargs=2, metavar=('ARCHIVE', 'DEST'), help="Режим распаковки. Аргументы: АРХИВ и ПУТЬ назначения (папка или файл).")
    
    parser.add_argument("-p", "--progress", action="store_true", help="Отображать индикатор прогресса в консоли.")
    parser.add_argument("-b", "--benchmark", action="store_true", help="Вывести время выполнения операции.")

    args = parser.parse_args()

    if args.compress:
        is_extract = False
        src_path, tgt_str = Path(args.compress[0]), args.compress[1]
    else:
        is_extract = True
        src_path, tgt_str = Path(args.extract[0]), args.extract[1]

    if not src_path.exists():
        print(f"Ошибка: {src_path} не найден"); sys.exit(1)

    if is_extract:
        suffix = "".join(src_path.suffixes).lower()
        algo = Algo.BZ2 if 'bz2' in suffix else Algo.ZSTD
        target = Path(tgt_str)
    else:
        algo = Algo.BZ2 if 'bz2' in tgt_str.lower() or args.algo == 'bz2' else Algo.ZSTD
        ext_algo = ".zst" if algo == Algo.ZSTD else ".bz2"
        
        if src_path.is_file():
            if src_path.suffix.lower() not in tgt_str.lower():
                tgt_str = tgt_str.replace(ext_algo, "") 
                tgt_str += src_path.suffix
        
        elif src_path.is_dir():
            if ".tar" not in tgt_str.lower():
                tgt_str = tgt_str.replace(ext_algo, "")
                tgt_str += ".tar"

        if ext_algo not in tgt_str.lower():
            tgt_str += ext_algo
            
        target = Path(tgt_str).resolve()

    if algo == Algo.ZSTD and not HAS_ZSTD:
        print("Ошибка: pip install zstandard"); sys.exit(1)

    mode_msg = "РАСПАКОВКА" if is_extract else "СЖАТИЕ"
    print(f"{'='*45}")
    print(f"Действие:  {mode_msg}")
    print(f"Источник:  {src_path.name}")
    print(f"Результат: {target.name}")
    print(f"Алгоритм:  {algo.name.upper()}")
    print(f"{'='*45}")

    pbar = None
    if args.progress:
        size = get_dir_size(src_path) if (not is_extract and src_path.is_dir()) else src_path.stat().st_size
        pbar = ProgressBar(size, message=mode_msg)
        pbar.start()

    start = time.time()
    try:
        if is_extract: extract(src_path, target, algo, pbar)
        else: compress(src_path, target, algo, pbar)
        if pbar: pbar.stop()
        print("Успешно завершено.")
    except Exception as e:
        if pbar: pbar.stop()
        print(f"Ошибка: {e}")

    if args.benchmark:
        print(f"⏱ Время: {time.time() - start:.4f} сек")

if __name__ == "__main__":
    main()
