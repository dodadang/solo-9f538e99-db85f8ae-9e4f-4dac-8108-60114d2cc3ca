//==============================================================================
// cursor_system.v
//
// Integration wrapper: cursor_overlay scanline engine + tile_rom.
// Exposes the ROM bus as debug outputs so the testbench (and any external
// observer) can record every ROM read and returned word.
//==============================================================================

module cursor_system (
    input  wire        clk,
    input  wire        rst,

    input  wire        cfg_valid,
    input  wire [2:0]  cfg_slot,
    input  wire        cfg_en,
    input  wire [3:0]  cfg_tile,
    input  wire signed [5:0] cfg_x0,
    input  wire signed [4:0] cfg_y0,

    output wire        de,
    output wire [3:0]  pixel,

    output wire [2:0]  frame_o,
    output wire [3:0]  line_o,
    output wire [5:0]  beat_o,

    output wire [5:0]  dbg_rom_addr,
    output wire [31:0] dbg_rom_data,
    output wire        dbg_rom_rd
);

    wire [5:0]  rom_addr;
    wire        rom_rd;
    wire [31:0] rom_data;

    cursor_overlay u_overlay (
        .clk        (clk),
        .rst        (rst),
        .cfg_valid  (cfg_valid),
        .cfg_slot   (cfg_slot),
        .cfg_en     (cfg_en),
        .cfg_tile   (cfg_tile),
        .cfg_x0     (cfg_x0),
        .cfg_y0     (cfg_y0),
        .rom_addr   (rom_addr),
        .rom_rd     (rom_rd),
        .rom_data   (rom_data),
        .de         (de),
        .pixel      (pixel),
        .frame_o    (frame_o),
        .line_o     (line_o),
        .beat_o     (beat_o)
    );

    tile_rom #(
        .AW       (6),
        .DW       (32),
        .DEPTH    (64),
        .MEM_FILE ("tiles.hex")
    ) u_rom (
        .clk  (clk),
        .addr (rom_addr),
        .q    (rom_data)
    );

    assign dbg_rom_addr = rom_addr;
    assign dbg_rom_data  = rom_data;
    assign dbg_rom_rd    = rom_rd;

endmodule
