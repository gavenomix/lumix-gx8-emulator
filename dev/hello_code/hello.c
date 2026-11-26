/* hello_code: our first own routine inside the GX8 firmware (emulator only, Level 0).
 *
 * Stands in for the screen redraw's call of eglSwapBuffers (postboot1 0x965392): paints one
 * rectangle with the same two calls the firmware itself uses for its screen clears
 * (vgSetfv(VG_CLEAR_COLOR) + vgClear), then goes on into eglSwapBuffers with the caller's
 * own arguments. The three firmware addresses come from link.ld.
 */
typedef unsigned int u32;

extern void vgSetfv(u32 type, int count, const u32 *values);
extern void vgClear(int x, int y, int w, int h);
extern u32 eglSwapBuffers(u32 dpy, u32 surface);

#define VG_CLEAR_COLOR 0x1121
#define ONE 0x3F800000u /* 1.0f as bits: no float code, so the float ABI never matters */

u32 hello(u32 dpy, u32 surface)
{
    volatile u32 rgba[4]; /* on the stack: the blob has no data section */
    rgba[0] = ONE;        /* red   */
    rgba[1] = 0;          /* green */
    rgba[2] = ONE;        /* blue  */
    rgba[3] = ONE;        /* alpha */
    vgSetfv(VG_CLEAR_COLOR, 4, (const u32 *)rgba);
    vgClear(300, 488, 120, 80); /* the firmware's own full clear is (0, 288, 720, 480) */
    return eglSwapBuffers(dpy, surface);
}
