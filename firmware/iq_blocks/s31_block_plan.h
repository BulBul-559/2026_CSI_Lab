// Two exact, predeclared IQB1 record lengths. Do not let a later READY
// change the geometry of an existing held or saved snapshot.
#pragma once
#ifndef LAB_S31_SHORT_BLOCKS
#error "The dual-length IQB1 receiver requires an explicit staging flag"
#endif
enum { QB_SHORT_PAIRS = 179456u, QB_SHORT_BYTES = 2u * QB_SHORT_PAIRS,
       QB_SHORT_COUNT = (QB_SHORT_BYTES + QB_BLOCK - 1) / QB_BLOCK };
_Static_assert(QB_SHORT_COUNT == 22u && QB_SHORT_BYTES % QB_BLOCK == 14848u &&
               QB_SHORT_COUNT <= QB_COUNT, "unexpected short IQB1 geometry");

typedef struct { unsigned pairs, bytes, count; } qb_plan_t;
static const qb_plan_t qb_long = {QB_PAIRS, QB_BYTES, QB_COUNT};
static const qb_plan_t qb_short = {QB_SHORT_PAIRS, QB_SHORT_BYTES, QB_SHORT_COUNT};
static const qb_plan_t *qb_pending, *qb_current;

static const qb_plan_t *qb_info_plan(const char *line) {
    if (!strcmp(line, "QBINFO")) return &qb_long;
    if (!strcmp(line, "QBINFO 179456")) return &qb_short;
    return NULL;
}

static unsigned qb_chunk_length(unsigned index) {
    unsigned left = qb_current->bytes - index * QB_BLOCK;
    return left < QB_BLOCK ? left : QB_BLOCK;
}
