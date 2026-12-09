//==============================================================================
// cursor_overlay.v
//
// Oscilloscope cursor overlay / scanline generator.
//
// Canvas geometry (fixed by the specification):
//   - Visible frame : 32 pixels wide (x = 0..31), 16 lines tall (y = 0..15)
//   - Cursor tiles  : 8 pixels wide x 4 rows high, 4-bit colour (16 tiles in
//                     the tile ROM, tile ids 0..15)
//   - Slots         : 8 (0..7), each selects one tile and a top-left origin
//                     x0 in -7..31 (signed 6-bit), y0 in -3..15 (signed 5-bit)
//
// Scan timing (one clock cycle = one beat; synchronous active-high reset):
//   - Each line is 46 beats: beats 0..13 blank (de=0), beats 14..45 emit the
//     32 active pixels x = beat-14 (de=1).
//   - A frame is 16 lines => 736 beats.  Cycle/beat index t maps to
//     beat = t mod 46, line = (t / 46) mod 16 after the cycle-0 reset beat.
//   - At the wrap from (line 15, beat 45) to (line 0, beat 0) the frame
//     configuration is latched from the LIVE configuration register as it was
//     before that edge.  A master write presented on the latch beat itself is
//     captured into live at the same edge but does NOT reach frame_cfg until
//     the next frame (changes inside a frame take effect next frame).
//   - Reset clears every slot (enable=0) and all scan/capture state; the first
//     beat after the reset edge is scan origin (line 0, blank beat 0).
//
// ROM interface (single-port synchronous ROM, one row = 8 x 4-bit nibbles =
// 32 bit, latency one beat):
//   rom_addr = {tile_id[3:0], row_index[1:0]}  (6 bit, 64 rows)
//   rom_data is the row word returned on the following beat; nibble k
//   (k = 0 is the LEFT-most tile pixel) lives at rom_data[k*4 +: 4].
//
// Fetch schedule inside every line's blank window:
//   beat 1 -> slot 0, beat 2 -> slot 1, ... beat 8 -> slot 7.
//   A read is issued only when the slot is enabled and its vertical span
//   intersects the current line (row index 0..3).  The returned word is
//   captured into row_q[slot] two edges later through the ret_tag pipeline.
//   All eight rows are resident before beat 14 (first active pixel).
//
// Colour rule: colour 0 is transparent; where several enabled slots cover a
// pixel with a non-zero nibble, the smallest slot number wins; with no cover
// the output is 4'd0.
//
// Synthesizable Verilog-2001/2012, single clock, synchronous reset, no
// inferred latches.  Flip-flop budget is well below 700 bits.
//==============================================================================

module cursor_overlay (
    input  wire        clk,
    input  wire        rst,            // synchronous active-high reset

    //---- master configuration port (at most one slot update per beat) --------
    input  wire        cfg_valid,      // strobe: this beat carries one update
    input  wire [2:0]  cfg_slot,        // slot index 0..7
    input  wire        cfg_en,          // slot enable
    input  wire [3:0]  cfg_tile,        // tile id 0..15
    input  wire signed [5:0] cfg_x0,    // top-left x, -7..31
    input  wire signed [4:0] cfg_y0,    // top-left y, -3..15

    //---- single-port synchronous tile ROM -----------------------------------
    output wire [5:0]  rom_addr,        // {tile[3:0], row[1:0]}
    output wire        rom_rd,          // 1: rom_addr is a real row fetch
    input  wire [31:0] rom_data,        // row word, valid one beat after addr

    //---- scan video output ---------------------------------------------------
    output wire        de,              // data enable (active beats 14..45)
    output wire [3:0]  pixel,           // 4-bit colour during de

    //---- observable scan coordinates (for the verification harness) ---------
    output wire [2:0]  frame_o,         // completed/ current frame counter
    output wire [3:0]  line_o,          // current line 0..15
    output wire [5:0]  beat_o           // current line beat 0..45
);

    localparam integer NSLOT   = 8;
    localparam [5:0]   BLANK_BEATS = 6'd14; // blank beats per line
    localparam integer ACTIVE  = 32;        // active pixels per line
    localparam integer LINE_BEATS = 46;      // 14 blank + 32 active
    localparam integer NLINES  = 16;

    //--------------------------------------------------------------------------
    // Scan counters
    //--------------------------------------------------------------------------
    reg [5:0] beat;       // 0..45
    reg [3:0] line;       // 0..15
    reg [2:0] frame_cnt;  // free-running frame count (wraps at 8)

    assign beat_o = beat;
    assign line_o = line;
    assign frame_o = frame_cnt;

    // Active pixel x coordinate for the current beat (valid when de).
    wire [5:0] px = beat - BLANK_BEATS;   // beat 14..45 -> 0..31

    assign de = (beat >= BLANK_BEATS);

    //--------------------------------------------------------------------------
    // Configuration storage: live (master writes) and frame (latched) banks
    //--------------------------------------------------------------------------
    reg               live_en   [0:NSLOT-1];
    reg [3:0]         live_tile [0:NSLOT-1];
    reg [5:0]         live_x0   [0:NSLOT-1]; // signed two's complement bits
    reg [4:0]         live_y0   [0:NSLOT-1];

    reg               fr_en     [0:NSLOT-1];
    reg [3:0]         fr_tile   [0:NSLOT-1];
    reg [5:0]         fr_x0     [0:NSLOT-1];
    reg [4:0]         fr_y0     [0:NSLOT-1];

    // Latched tile row for every slot for the current line (32 bit = 8 nibbles,
    // nibble k at bits [4k +: 4], k = left-to-right tile column).
    reg [31:0]        row_q     [0:NSLOT-1];

    //--------------------------------------------------------------------------
    // Per-slot coverage / row selection, purely combinational from the frame
    // configuration and the current scan line / pixel column.
    //--------------------------------------------------------------------------
    wire        need    [0:NSLOT-1]; // slot's vertical span crosses `line`
    wire [1:0]  row_sel [0:NSLOT-1]; // tile row to fetch (0..3) when need
    wire        hcov    [0:NSLOT-1]; // current pixel x lies in tile columns
    wire [3:0]  nib     [0:NSLOT-1]; // selected tile nibble
    wire        cand_v  [0:NSLOT-1]; // candidate contributes a visible colour
    wire [3:0]  cand    [0:NSLOT-1]; // candidate colour (0 when invalid)

    genvar g;
    generate
      for (g = 0; g < NSLOT; g = g + 1) begin : g_slot
        // Sign-extend stored origins to 7 bits for safe subtraction.
        wire signed [6:0] y0e = { {2{fr_y0[g][4]}}, fr_y0[g] }; // 5 -> 7
        wire signed [6:0] dy  = $signed({2'b00, line}) - y0e;  // line - y0

        assign need[g]    = fr_en[g] && (dy >= 0) && (dy < 4);
        assign row_sel[g] = dy[1:0];

        wire signed [6:0] x0e = { fr_x0[g][5], fr_x0[g] };      // 6 -> 7
        wire signed [6:0] dx  = $signed({1'b0, px}) - x0e;      // x - x0
        assign hcov[g] = (dx >= 0) && (dx <= 7);

        wire [2:0] ksel = hcov[g] ? dx[2:0] : 3'd0;
        assign nib[g]   = row_q[g][ksel*4 +: 4];

        assign cand_v[g] = need[g] && hcov[g] && (nib[g] != 4'd0);
        assign cand[g]   = cand_v[g] ? nib[g] : 4'd0;
      end
    endgenerate

    //--------------------------------------------------------------------------
    // Blank-window fetch scheduler: beat b (1..8) issues slot b-1.
    //--------------------------------------------------------------------------
    wire        iss_win  = (beat >= 6'd1) && (beat <= 6'd8);
    wire [5:0]  iss_slot6 = beat - 6'd1;
    wire [2:0]  iss_slot  = iss_slot6[2:0];
    wire        iss_go    = iss_win && need[iss_slot];

    assign rom_addr = iss_go ? {fr_tile[iss_slot], row_sel[iss_slot]}
                             : 6'd0;
    assign rom_rd   = iss_go;

    // Return pipeline tag: at every edge ret_tag/ret_v describe the slot whose
    // ROM word is on rom_data during the current cycle (the read issued one
    // beat earlier).  The capture below uses the OLD tag/data at the edge.
    reg [2:0] ret_tag;
    reg       ret_v;

    //--------------------------------------------------------------------------
    // Winner priority: smallest slot number with a non-zero pixel wins.
    // Descending blocking scan with unconditional default yields the lowest
    // valid index (slot 0 is evaluated last and overrides all others).
    //--------------------------------------------------------------------------
    reg [3:0] out_pix;
    integer   pi;
    always @* begin
        out_pix = 4'd0;
        for (pi = NSLOT-1; pi >= 0; pi = pi - 1) begin
            if (cand_v[pi]) out_pix = cand[pi];
        end
    end

    assign pixel = de ? out_pix : 4'd0;

    //--------------------------------------------------------------------------
    // Sequential state: synchronous reset, config shadow, scan counters,
    // frame latch and ROM return capture.
    //--------------------------------------------------------------------------
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            beat       <= 6'd0;
            line       <= 4'd0;
            frame_cnt  <= 3'd0;
            ret_tag    <= 3'd0;
            ret_v      <= 1'b0;
            for (i = 0; i < NSLOT; i = i + 1) begin
                live_en[i]   <= 1'b0;
                live_tile[i] <= 4'd0;
                live_x0[i]   <= 6'd0;
                live_y0[i]   <= 5'd0;
                fr_en[i]     <= 1'b0;
                fr_tile[i]   <= 4'd0;
                fr_x0[i]     <= 6'd0;
                fr_y0[i]     <= 5'd0;
                row_q[i]     <= 32'd0;
            end
        end else begin
            //---- master configuration write into the live shadow ----------
            if (cfg_valid) begin
                live_en[cfg_slot]   <= cfg_en;
                live_tile[cfg_slot] <= cfg_tile;
                live_x0[cfg_slot]   <= cfg_x0;
                live_y0[cfg_slot]   <= cfg_y0;
            end

            //---- capture the ROM row returned for the previous issue -------
            if (ret_v) begin
                row_q[ret_tag] <= rom_data;
            end
            ret_tag <= iss_slot;
            ret_v   <= iss_go;

            //---- scan line / frame counters and frame-configuration latch -
            if (beat == LINE_BEATS-1) begin          // beat 45: end of line
                beat <= 6'd0;
                if (line == NLINES-1) begin          // line 15: end of frame
                    line      <= 4'd0;
                    frame_cnt <= frame_cnt + 3'd1;
                    // Latch the live bank as it was BEFORE this edge (a write
                    // presented on this same beat only updates live).
                    for (i = 0; i < NSLOT; i = i + 1) begin
                        fr_en[i]   <= live_en[i];
                        fr_tile[i] <= live_tile[i];
                        fr_x0[i]   <= live_x0[i];
                        fr_y0[i]   <= live_y0[i];
                    end
                end else begin
                    line <= line + 4'd1;
                end
            end else begin
                beat <= beat + 6'd1;
            end
        end
    end

    //--------------------------------------------------------------------------
    // Assertions / simulation-only checks (ignored by synthesis).
    //--------------------------------------------------------------------------
    // synopsys translate_off
    initial begin
        if (NSLOT != 8) begin
            $display("cursor_overlay: NSLOT must be 8");
        end
    end
    // synopsys translate_on

endmodule
