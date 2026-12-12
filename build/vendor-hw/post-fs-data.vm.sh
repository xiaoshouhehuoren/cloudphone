#!/system/bin/sh

## enable memfd if ashmem is missing
[ -c /dev/ashmem ] || setprop sys.use_memfd 1
