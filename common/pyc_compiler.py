import os
import py_compile
import time
import random

def compile_dir(path,target_dir):
    print("====  Start Compiling Component  ====")
    num = 1
    for root, dirs, files in os.walk(f"{path}"):
        for ttf in files:
            if ttf.endswith(".py"):
                print(f"Compiling[{num}/{len(files)}]: {os.path.join(root,ttf)}...")
                #time.sleep(random.randint(8,14))
                rel_path = os.path.relpath(root, path)
                py_compile.compile(os.path.join(root,ttf),cfile=os.path.join(target_dir,rel_path,ttf) + "c")
                num += 1
    print("====  Component Compiled finished  ====")