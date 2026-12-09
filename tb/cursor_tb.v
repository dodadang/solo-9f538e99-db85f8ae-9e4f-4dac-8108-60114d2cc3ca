//==============================================================================
// cursor_tb.v
//
// Cycle-accurate testbench for cursor_system (overlay + synchronous ROM).
//
// Inputs (read from the simulation working directory):
//   tiles.hex : 64 hex words, one per ROM row ({tile[3:0],row[1:0]} order),
//               word nibble k (bits [4k+:4]) = left-to-right tile column k.
//   rst.hex   : N lines, each 0/1; rst_ev[c] is the synchronous reset level
//               driven for cycle c (sampled at that cycle's rising edge).
//   cfg.hex   : N lines, each a 24-bit hex packed configuration vector:
//                 [23]    cfg_valid
//                 [22:20] cfg_slot   (0..7)
//                 [19]    cfg_en
//                 [18:15] cfg_tile   (0..15)
//                 [14:9]  cfg_x0     (6-bit two's complement, -7..31)
//                 [8:4]   cfg_y0     (5-bit two's complement, -3..15)
//               [3:0]    unused
//   plusarg +CYCLES=N : number of cycles to run (default 736, max 3000).
//
// Outputs (written to the working directory):
//   trace.tsv  : one line per cycle, tab separated:
//     cycle rst cfgv cfgslot cfgen cfgtile cfgx0 cfgy0 de pixel(hex)
//     line beat frame rom_addr(hex) rom_data(hex) rom_rd
//   frames.txt : for every fully completed frame:
//     FRAME <sequence> <frame_counter>
//     followed by 16 lines of 32 hex nibbles (row-major, x left to right).
//
// The clock is pulsed manually once per cycle so that input vector c is
// stable before the rising edge of cycle c and all outputs are sampled after
// the edge has settled; trace line c therefore describes beat c of the scan
// (cycle 0 is the initial reset beat at line 0 / blank beat 0).
//==============================================================================

`timescale 1ns/1ps

module cursor_tb;

    localparam integer MAXC = 3000;
    localparam integer HALF = 5; // ns per clock half

    reg         clk = 1'b0;
    reg         rst = 1'b0;
    reg         cfg_valid = 1'b0;
    reg [2:0]   cfg_slot = 3'd0;
    reg         cfg_en = 1'b0;
    reg [3:0]   cfg_tile = 4'd0;
    reg signed [5:0] cfg_x0 = 6'sd0;
    reg signed [4:0] cfg_y0 = 5'sd0;

    wire        de;
    wire [3:0]  pixel;
    wire [2:0]  frame_o;
    wire [3:0]  line_o;
    wire [5:0]  beat_o;
    wire [5:0]  rom_addr;
    wire [31:0] rom_data;
    wire        rom_rd;

    cursor_system dut (
        .clk            (clk),
        .rst            (rst),
        .cfg_valid      (cfg_valid),
        .cfg_slot       (cfg_slot),
        .cfg_en         (cfg_en),
        .cfg_tile       (cfg_tile),
        .cfg_x0         (cfg_x0),
        .cfg_y0         (cfg_y0),
        .de             (de),
        .pixel          (pixel),
        .frame_o        (frame_o),
        .line_o         (line_o),
        .beat_o         (beat_o),
        .dbg_rom_addr   (rom_addr),
        .dbg_rom_data   (rom_data),
        .dbg_rom_rd     (rom_rd)
    );

    reg [23:0] cfg_ev [0:MAXC-1];
    reg [0:0]  rst_ev [0:MAXC-1];
    reg [3:0]  frame_mem [0:16*32-1];

    integer ncycles;
    integer cyc;
    integer x;
    integer y;
    integer fseq;
    integer tf;
    integer ff;

    initial begin
        ncycles = 736;
        $value$plusargs("CYCLES=%d", ncycles);

        $readmemh("cfg.hex", cfg_ev);
        $readmemh("rst.hex", rst_ev);

        tf = $fopen("trace.tsv", "w");
        ff = $fopen("frames.txt", "w");
        fseq = 0;

        for (cyc = 0; cyc < ncycles; cyc = cyc + 1) begin
            //---- drive the cycle-c input vector before the rising edge ----
            rst       = rst_ev[cyc][0];
            cfg_valid = cfg_ev[cyc][23];
            cfg_slot  = cfg_ev[cyc][22:20];
            cfg_en    = cfg_ev[cyc][19];
            cfg_tile  = cfg_ev[cyc][18:15];
            cfg_x0    = cfg_ev[cyc][14:9];
            cfg_y0    = cfg_ev[cyc][8:4];

            //---- one clock pulse: rising edge samples the vector ----------
            clk = 1'b0;
            #(HALF);
            clk = 1'b1;
            #(HALF); // settle NBA updates and combinational outputs

            //---- per-cycle trace ------------------------------------------
            $fwrite(tf,
                "%0d\t%0d\t%0d\t%0d\t%0d\t%0d\t%0d\t%0d\t%0d\t%0x\t%0d\t%0d\t%0d\t%0h\t%08h\t%0d\n",
                cyc, rst, cfg_valid, cfg_slot, cfg_en, cfg_tile,
                cfg_x0, cfg_y0,
                de, pixel, line_o, beat_o, frame_o,
                rom_addr, rom_data, rom_rd);

            //---- accumulate the frame image -------------------------------
            if (de) begin
                frame_mem[line_o*32 + (beat_o - 6'd14)] = pixel;
            end
            if ((line_o == 4'd15) && (beat_o == 6'd45)) begin
                $fwrite(ff, "FRAME %0d %0d\n", fseq, frame_o);
                for (y = 0; y < 16; y = y + 1) begin
                    for (x = 0; x < 32; x = x + 1) begin
                        $fwrite(ff, "%x", frame_mem[y*32 + x]);
                    end
                    $fwrite(ff, "\n");
                end
                fseq = fseq + 1;
            end

            clk = 1'b0;
            #(HALF);
        end

        $fclose(tf);
        $fclose(ff);
        $display("TB_DONE cycles=%0d frames=%0d", ncycles, fseq);
        #10;
        $finish;
    end

    // Watchdog against hangs.
    initial begin
        #(20_000_000);
        $display("TB_TIMEOUT");
        $finish;
    end

endmodule
