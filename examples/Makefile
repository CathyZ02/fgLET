# Run from the examples directory with make run PYTHON=python3.13
PYTHON ?= python3.13
PYLIBDIR := $(shell "$(PYTHON)" -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')
PYEXE := $(shell "$(PYTHON)" -c 'import sys; print(sys.executable)')
YAML ?= ../benchmarks/RTSS 21.yaml
METHOD ?= Lyr-EdgeJob

example: example.c ../include/fglet.h ../libfglet.so
	$(CC) $(CPPFLAGS) -I../include $(CFLAGS) -Wall -Wextra -std=c11 $< -o $@ $(LDFLAGS) \
		-L.. -lfglet -L"$(PYLIBDIR)" -Wl,--no-as-needed -lpython3.13 -Wl,--as-needed \
		-Wl,-rpath,'$$ORIGIN/..' -Wl,-rpath,"$(PYLIBDIR)" $(LDLIBS)

.PHONY: run
run: example
	@FGLET_PYTHON="$(PYEXE)" ./example "$(YAML)" "$(METHOD)"
