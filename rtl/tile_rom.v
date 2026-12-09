//==============================================================================
// tile_rom.v
//
// Single-port synchronous ROM holding the 16 cursor tiles.
//
// Layout: 16 tiles x 4 rows = 64 rows; each row is 8 pixels of 4 bits packed
// into a 32-bit word.  Address = {tile_id[3:0], row[1:0]}; data is returned
// one clock edge after the address is presented (standard synchronous ROM).
//
// The memory contents are loaded at simulation time from MEM_FILE (a
// $readmemh file with 64 hex words, one per ROM row).  In synthesis the
// initial block is ignored and the ROM can be replaced by a vendor memory /
// initialised ROM; the port contract is what cursor_overlay depends on.
//==============================================================================

module tile_rom #(
    parameter integer AW       = 6,
    parameter integer DW       = 32,
    parameter integer DEPTH    = 64,   // 16 tiles * 4 rows
    parameter string  MEM_FILE = "tiles.hex"
) (
    input  wire             clk,
    input  wire [AW-1:0]    addr,
    output reg  [DW-1:0]    q
);

    reg [DW-1:0] mem [0:DEPTH-1];

    initial begin
        if (MEM_FILE != "") begin
            $readmemh(MEM_FILE, mem);
        end
    end

    always @(posedge clk) begin
        q <= mem[addr];
    end

endmodule
