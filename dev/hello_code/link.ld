/* hello_code: one blob of code at BLOB (given by build.py with --defsym), nothing else. */
vgSetfv        = 0x009FA3EA + 1;   /* Thumb; tools/emu/vgnames.py, tag RUN */
vgClear        = 0x009FAB04 + 1;   /* Thumb; tools/emu/vgnames.py, tag RUN */
eglSwapBuffers = 0x0097867E + 1;   /* Thumb; vgnames.SWAP, named by the firmware's EGL table */
ENTRY(hello)
SECTIONS
{
    . = BLOB;
    .text : { *(.text.hello) *(.text*) *(.rodata*) }
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.attributes) *(.comment) *(.note*) }
    .data : { *(.data*) }
    .bss  : { *(.bss*) *(COMMON) }
}
